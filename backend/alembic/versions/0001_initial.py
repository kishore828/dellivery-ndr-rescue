"""initial schema: tenants, brands, shipments, ndr_events, conversations,
messages, timeline_events, action_executions, reminder_jobs, opt_outs,
ai_usage, evaluation_results, poll_cursor"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from alembic import context, op  # noqa: E402
import sqlalchemy as sa  # noqa: E402

from app.db import Base  # noqa: E402
from app import models  # noqa: E402,F401

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # render_as_batch is enabled for SQLite; emit metadata tables directly
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
