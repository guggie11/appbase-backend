"""give roles stored with an empty slug a unique one

Before #118 a name with no a-z or 0-9 ("!!!") was saved with slug "". The
unique constraint allows only one such row, and it blocked nothing else
once #118 refused new ones, but it is still a role nobody can address by
slug. It gets "role-<id as 32 hex>": unique, stable, and plainly generated.

The downgrade leaves the data alone: an empty slug is the bug being fixed.

Revision ID: b2d3f4a5c6e7
Revises: a1c2e3d4f5b6
"""
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2d3f4a5c6e7"
down_revision: str | None = "a1c2e3d4f5b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    # At most one row: slug is unique. Read in Python so the id formats of
    # PostgreSQL (uuid) and SQLite (32 hex chars) need no dialect SQL.
    rows = conn.execute(sa.text("SELECT id FROM roles WHERE slug = ''")).all()
    for (role_id,) in rows:
        slug = "role-" + uuid.UUID(str(role_id)).hex
        conn.execute(
            sa.text("UPDATE roles SET slug = :slug WHERE slug = '' AND id = :id"),
            {"slug": slug, "id": role_id},
        )


def downgrade() -> None:
    pass
