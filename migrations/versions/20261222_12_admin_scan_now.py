"""One-off private scans do not require or alter a plan."""
import sqlalchemy as sa
from alembic import op

revision = "20261222_12"
down_revision = "20261222_11"
branch_labels = None
depends_on = None


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns("admin_scan_runs")
    if not any(col["name"] == "manual_by" for col in columns):
        with op.batch_alter_table("admin_scan_runs", table_kwargs={"sqlite_autoincrement": True}) as batch:
            batch.add_column(sa.Column("manual_by", sa.Integer, nullable=True))
            batch.create_foreign_key("fk_admin_scan_manual_by", "users", ["manual_by"], ["id"], ondelete="CASCADE")


def downgrade():
    with op.batch_alter_table("admin_scan_runs", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.drop_constraint("fk_admin_scan_manual_by", type_="foreignkey")
        batch.drop_column("manual_by")
