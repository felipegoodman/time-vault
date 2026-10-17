"""enable timescale hypertable and compression

Revision ID: c8f3a2b1d4e5
Revises: bf55a12d6b6c
Create Date: 2026-10-17

"""

from typing import Sequence, Union

from alembic import op

revision: str = "c8f3a2b1d4e5"
down_revision: Union[str, None] = "bf55a12d6b6c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb;")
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
    op.execute(
        """
        ALTER TABLE time_entries SET (
            timescaledb.compress = false
        );
        """
    )
