"""first pass text: the first decoding of segments the final pass listened to again

Downgrading drops these first decodings; the kept, more confident text stays in asr_text.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcript_segments", sa.Column("first_pass_text", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("transcript_segments", "first_pass_text")
