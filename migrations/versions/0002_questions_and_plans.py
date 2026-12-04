"""questions with answers, and plans, in meeting notes

Existing open questions become questions without an answer. Downgrading keeps every question as an
open question; only the answers are lost.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

EMPTY = sa.text("'[]'::jsonb")


def upgrade() -> None:
    for name in ("plans", "questions"):
        op.add_column(
            "meeting_summaries",
            sa.Column(
                name, postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=EMPTY
            ),
        )
        op.alter_column("meeting_summaries", name, server_default=None)
    op.execute(
        """
        UPDATE meeting_summaries SET questions = (
            SELECT coalesce(jsonb_agg(item || '{"answer": null, "answer_segment_ids": []}'), '[]')
            FROM jsonb_array_elements(open_questions) AS item
        )
        """
    )
    op.drop_column("meeting_summaries", "open_questions")


def downgrade() -> None:
    op.add_column(
        "meeting_summaries",
        sa.Column(
            "open_questions",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=EMPTY,
        ),
    )
    op.alter_column("meeting_summaries", "open_questions", server_default=None)
    op.execute(
        """
        UPDATE meeting_summaries SET open_questions = (
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'text', item->'text', 'segment_ids', item->'segment_ids')), '[]')
            FROM jsonb_array_elements(questions) AS item
        )
        """
    )
    op.drop_column("meeting_summaries", "questions")
    op.drop_column("meeting_summaries", "plans")
