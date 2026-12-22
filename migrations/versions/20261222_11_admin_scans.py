"""Private per-target schedules and result queue, empty by default."""
import sqlalchemy as sa
from alembic import op

revision = "20261222_11"
down_revision = "20261019_10"
branch_labels = None
depends_on = None


def upgrade():
    # A database initialized via db.create_all() may already have the tables.
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "admin_scan_plans" not in tables:
        op.create_table(
            "admin_scan_plans",
            sa.Column("target_id", sa.Integer, sa.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("owner_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("mode", sa.String(16), nullable=False),
            sa.Column("interval_minutes", sa.Integer),
            sa.Column("times", sa.JSON, nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("next_scan_at", sa.DateTime(timezone=True)),
        )
        op.create_index("ix_admin_scan_plans_next_scan_at", "admin_scan_plans", ["next_scan_at"])
    if "admin_scan_runs" not in tables:
        op.create_table(
            "admin_scan_runs",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("target_id", sa.Integer, sa.ForeignKey("steam_targets.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True)),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            sa.Column("credits", sa.Integer, nullable=False),
            sa.Column("total_items", sa.Integer),
            sa.Column("item_types", sa.Integer),
            sa.Column("coverage", sa.String(32)),
            sa.Column("error", sa.Text),
            sa.Column("payload_gzip", sa.LargeBinary),
            sa.UniqueConstraint("target_id", "scheduled_at", name="uq_admin_scan_slot"),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_admin_scan_runs_scheduled_at", "admin_scan_runs", ["scheduled_at"])
        op.create_index("ix_admin_scan_queue", "admin_scan_runs", ["status", "scheduled_at"])
        op.create_index("ix_admin_scan_active", "admin_scan_runs", ["target_id"], unique=True,
                        sqlite_where=sa.text("status IN ('queued', 'running')"))


def downgrade():
    op.drop_table("admin_scan_runs")
    op.drop_table("admin_scan_plans")
