"""add ai_usage.latency_ms and shipments.addr_landmark"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_add_ai_latency_and_landmark"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "shipments" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("shipments")}
        if "addr_landmark" not in cols:
            op.add_column("shipments", sa.Column(
                "addr_landmark", sa.String(length=200), nullable=False, server_default=""
            ))
    if "ai_usage" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("ai_usage")}
        if "latency_ms" not in cols:
            op.add_column("ai_usage", sa.Column(
                "latency_ms", sa.Integer(), nullable=False, server_default="0"
            ))


def downgrade() -> None:
    with op.batch_alter_table("ai_usage") as batch:
        batch.drop_column("latency_ms")
    with op.batch_alter_table("shipments") as batch:
        batch.drop_column("addr_landmark")
