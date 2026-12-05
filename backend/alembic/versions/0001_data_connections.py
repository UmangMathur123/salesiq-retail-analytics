"""Initial schema including multi-workspace isolation and Data Connections tables.

Revision ID: 0001_data_connections
Revises:
Create Date: 2026-12-02
"""

from alembic import op
from app.db.models import Base

revision = "0001_data_connections"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
