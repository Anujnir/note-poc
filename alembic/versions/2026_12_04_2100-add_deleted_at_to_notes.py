"""add deleted_at to notes

Revision ID: 7a4d2c6e8f10
Revises: bc8511c07b3f
Create Date: 2026-12-04 21:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "7a4d2c6e8f10"
down_revision: Union[str, Sequence[str], None] = "bc8511c07b3f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("notes", sa.Column("deleted_at", sa.DateTime(), nullable=True))
    op.create_index(op.f("ix_notes_deleted_at"), "notes", ["deleted_at"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_notes_deleted_at"), table_name="notes")
    op.drop_column("notes", "deleted_at")
