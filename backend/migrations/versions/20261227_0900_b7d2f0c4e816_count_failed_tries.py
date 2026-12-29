"""count failed tries

H2: ``attempt`` goes up each time a worker takes a job, and a healthy file is
taken twice (extract, embed), so it can't also count the tries. ``failed_tries``
does. ``outage_since`` starts the six hours an outage may last.

Both have defaults, so the previous version of the app runs on this schema.
The downgrade drops the two columns and keeps every job.

Revision ID: b7d2f0c4e816
Revises: a1c4e7f20b95
Create Date: 2026-12-27 09:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2f0c4e816"
down_revision: str | Sequence[str] | None = "a1c4e7f20b95"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ingestion_jobs",
        sa.Column("failed_tries", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "ingestion_jobs",
        sa.Column("outage_since", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_ingestion_jobs_failed_tries"), "ingestion_jobs", "failed_tries >= 0"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_ingestion_jobs_failed_tries"), "ingestion_jobs", type_="check")
    op.drop_column("ingestion_jobs", "outage_since")
    op.drop_column("ingestion_jobs", "failed_tries")
