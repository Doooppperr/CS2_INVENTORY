"""QQ 群通知。群订阅独立于平台成员的个人监控列表。"""
from __future__ import annotations

from cryptography.fernet import InvalidToken

from .database import db
from .models import utcnow
from .password_vault import _fernet


class QQBot(db.Model):
    __tablename__ = "qq_bots"

    id = db.Column(db.Integer, primary_key=True, default=1)
    app_id = db.Column(db.String(64), nullable=False)
    secret_ciphertext = db.Column(db.Text, nullable=False)
    bind_digest = db.Column(db.String(128))
    bind_expires_at = db.Column(db.DateTime(timezone=True))
    pending_openid = db.Column(db.String(128))
    pending_name = db.Column(db.String(128))
    callback_at = db.Column(db.DateTime(timezone=True))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    def set_secret(self, value: str) -> None:
        self.secret_ciphertext = _fernet().encrypt(value.encode()).decode("ascii")

    def get_secret(self) -> str | None:
        if not self.secret_ciphertext:
            return None
        try:
            return _fernet().decrypt(self.secret_ciphertext.encode("ascii")).decode()
        except (InvalidToken, UnicodeError, ValueError):
            return None


class QQGroup(db.Model):
    __tablename__ = "qq_groups"
    __table_args__ = {"sqlite_autoincrement": True}

    id = db.Column(db.Integer, primary_key=True)
    openid = db.Column(db.String(128), nullable=False, unique=True)
    name = db.Column(db.String(128), nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=True)
    can_send = db.Column(db.Boolean)
    notify_added = db.Column(db.Boolean, nullable=False, default=True)
    notify_removed = db.Column(db.Boolean, nullable=False, default=True)
    notify_protected = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    # 创建后仅由本群主动消息权限事件更新时间，改名等设置不影响投递结果回写。
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class QQSubscription(db.Model):
    __tablename__ = "qq_subscriptions"

    group_id = db.Column(db.Integer, db.ForeignKey("qq_groups.id", ondelete="CASCADE"), primary_key=True)
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class QQBaseline(db.Model):
    __tablename__ = "qq_baselines"

    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True)
    scanned_at = db.Column(db.DateTime(timezone=True), nullable=False)
    payload_gzip = db.Column(db.LargeBinary, nullable=False)


class QQDelivery(db.Model):
    __tablename__ = "qq_deliveries"
    __table_args__ = (
        db.Index("ix_qq_delivery_due", "status", "next_attempt_at"),
        db.Index("ix_qq_delivery_group", "group_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("qq_groups.id", ondelete="CASCADE"), nullable=False)
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="SET NULL"))
    kind = db.Column(db.String(16), nullable=False, default="change")
    event_key = db.Column(db.String(160), nullable=False, unique=True)
    content = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="pending")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    next_attempt_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
    sent_at = db.Column(db.DateTime(timezone=True))
    error = db.Column(db.Text)
