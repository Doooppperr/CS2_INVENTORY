"""QQ 群通知、库存基线与待发送消息。"""
import sqlalchemy as sa
from alembic import op

revision = "20261230_15"
down_revision = "20261227_14"
branch_labels = None
depends_on = None


def _time(name, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade():
    # 初始迁移用当前元数据建表，新装时这些表和索引可能已存在。
    op.create_table(
        "qq_bots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("app_id", sa.String(64), nullable=False),
        sa.Column("secret_ciphertext", sa.Text, nullable=False),
        sa.Column("bind_digest", sa.String(128)),
        _time("bind_expires_at", True),
        sa.Column("pending_openid", sa.String(128)),
        sa.Column("pending_name", sa.String(128)),
        _time("callback_at", True),
        _time("updated_at"), if_not_exists=True,
    )
    op.create_table(
        "qq_groups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("openid", sa.String(128), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("can_send", sa.Boolean),
        sa.Column("notify_added", sa.Boolean, nullable=False),
        sa.Column("notify_removed", sa.Boolean, nullable=False),
        sa.Column("notify_protected", sa.Boolean, nullable=False),
        _time("created_at"), _time("updated_at"),
        sqlite_autoincrement=True, if_not_exists=True,
    )
    op.create_table(
        "qq_subscriptions",
        sa.Column("group_id", sa.Integer, sa.ForeignKey("qq_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("target_id", sa.Integer, sa.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True),
        _time("created_at"), if_not_exists=True,
    )
    op.create_index("ix_qq_subscriptions_target_id", "qq_subscriptions", ["target_id"], if_not_exists=True)
    op.create_table(
        "qq_baselines",
        sa.Column("target_id", sa.Integer, sa.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True),
        _time("scanned_at"),
        sa.Column("payload_gzip", sa.LargeBinary, nullable=False), if_not_exists=True,
    )
    op.create_table(
        "qq_deliveries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("group_id", sa.Integer, sa.ForeignKey("qq_groups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_id", sa.Integer, sa.ForeignKey("steam_targets.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("event_key", sa.String(160), nullable=False, unique=True),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        _time("next_attempt_at"), _time("created_at"), _time("updated_at"), _time("sent_at", True),
        sa.Column("error", sa.Text),
        sqlite_autoincrement=True, if_not_exists=True,
    )
    op.create_index("ix_qq_delivery_due", "qq_deliveries", ["status", "next_attempt_at"], if_not_exists=True)
    op.create_index("ix_qq_delivery_group", "qq_deliveries", ["group_id", "id"], if_not_exists=True)


def downgrade():
    for table in ("qq_deliveries", "qq_baselines", "qq_subscriptions", "qq_groups", "qq_bots"):
        op.drop_table(table)
