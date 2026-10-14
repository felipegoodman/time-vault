"""create time_entries hypertable

Revision ID: 0001
Revises:
Create Date: 2026-03-26

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb;")

    op.create_table(
        "time_entries",
        sa.Column("start_time", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(length=50), nullable=False),
        sa.Column("project_id", sa.String(length=50), nullable=True),
        sa.Column("end_time", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("start_time", "id"),
    )

    op.create_index(
        "idx_user_time",
        "time_entries",
        ["user_id", sa.text("start_time DESC")],
        unique=False,
    )
    op.create_index(
        "idx_project_time",
        "time_entries",
        ["project_id", sa.text("start_time DESC")],
        unique=False,
    )

    op.execute(
        "SELECT create_hypertable('time_entries', by_range('start_time', INTERVAL '1 month'));"
    )

    op.execute(
        """
        ALTER TABLE time_entries SET (
            timescaledb.compress,
            timescaledb.compress_orderby = 'start_time DESC',
            timescaledb.compress_segmentby = 'user_id'
        );
        """
    )
    op.execute(
        "SELECT add_compression_policy('time_entries', INTERVAL '30 days');"
    )


def downgrade() -> None:
    op.execute(
        "SELECT remove_compression_policy('time_entries', if_exists => true);"
    )
    op.drop_index("idx_project_time", table_name="time_entries")
    op.drop_index("idx_user_time", table_name="time_entries")
    op.drop_table("time_entries")
