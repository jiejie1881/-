"""Store the latest driver-shared location per dispatch task."""

from alembic import op
import sqlalchemy as sa

revision = "20261119_31"
down_revision = "20261108_30"
branch_labels = depends_on = None


def upgrade():
    op.add_column("dispatch_orders", sa.Column("driver_latitude", sa.Numeric(9, 6)))
    op.add_column("dispatch_orders", sa.Column("driver_longitude", sa.Numeric(9, 6)))
    op.add_column("dispatch_orders", sa.Column("driver_location_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("dispatch_orders", "driver_location_at")
    op.drop_column("dispatch_orders", "driver_longitude")
    op.drop_column("dispatch_orders", "driver_latitude")
