"""create document chunks

W2b: chunk text in Postgres (D-3) with deterministic IDs (D-7). The keyword
search column (search_vector + GIN index) is added with H4, not now.

Revision ID: 08c2872510bc
Revises: 9fb5919e268b
Create Date: 2026-12-18 05:11:03.225847+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "08c2872510bc"
down_revision: str | Sequence[str] | None = "9fb5919e268b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=False),
        sa.Column("page_end", sa.Integer(), nullable=False),
        sa.Column("section_path", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_document_chunks_chunk_index_non_negative")
        ),
        sa.CheckConstraint(
            "page_start >= 1 AND page_end >= page_start", name=op.f("ck_document_chunks_page_range")
        ),
        sa.CheckConstraint("token_count > 0", name=op.f("ck_document_chunks_token_count_positive")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fk_document_chunks_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            name="fk_document_chunks_version",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_chunks")),
        sa.UniqueConstraint(
            "document_version_id",
            "chunk_index",
            name=op.f("uq_document_chunks_document_version_id_chunk_index"),
        ),
    )
    op.create_index(
        "ix_document_chunks_tenant_version",
        "document_chunks",
        ["tenant_id", "document_version_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_tenant_version", table_name="document_chunks")
    op.drop_table("document_chunks")
