"""allow cancelled documents

CG: a person can mark a document as cancelled. Search returns ACTIVE documents
only, so the new status hides one without any other change.

The downgrade refuses while cancelled documents exist: the old schema has no
status for them, and turning them ACTIVE would put withdrawn rules back into
the answers.

Revision ID: a1c4e7f20b95
Revises: 08c2872510bc
Create Date: 2026-12-25 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1c4e7f20b95"
down_revision: str | Sequence[str] | None = "08c2872510bc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_documents_status"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_status"),
        "documents",
        "status IN ('ACTIVE', 'CANCELLED', 'DELETING', 'DELETED')",
    )


def downgrade() -> None:
    cancelled = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM documents WHERE status = 'CANCELLED'"))
        .scalar_one()
    )
    if cancelled:
        raise RuntimeError(
            f"{cancelled} document(s) are cancelled; restore or delete them before this downgrade"
        )
    op.drop_constraint(op.f("ck_documents_status"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_status"),
        "documents",
        "status IN ('ACTIVE', 'DELETING', 'DELETED')",
    )
