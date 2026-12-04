"""drop devices: the project moved from a hardware recorder to the desktop app (2026-12-04)

Removes the devices table, meetings.device_id and the 'device' meeting source. Upgrading refuses to
run while a meeting still has source 'device', so no recording is lost silently. Downgrading
recreates the empty table and column.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    kept = op.get_bind().scalar(sa.text("SELECT count(*) FROM meetings WHERE source = 'device'"))
    if kept:
        raise RuntimeError(
            f"{kept} meeting(s) were recorded by a device; delete them before upgrading, "
            "or they would be left with an unsupported source."
        )
    op.drop_constraint(op.f("fk_meetings_device_id_devices"), "meetings", type_="foreignkey")
    op.drop_column("meetings", "device_id")
    op.drop_table("devices")
    op.drop_constraint(op.f("ck_meetings_source"), "meetings", type_="check")
    op.create_check_constraint(
        op.f("ck_meetings_source"), "meetings", "source IN ('browser', 'upload')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_meetings_source"), "meetings", type_="check")
    op.create_check_constraint(
        op.f("ck_meetings_source"), "meetings", "source IN ('browser', 'upload', 'device')"
    )
    op.create_table(
        "devices",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("battery_percent", sa.Integer(), nullable=True),
        sa.Column("firmware_version", sa.String(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("battery_percent BETWEEN 0 AND 100", name=op.f("ck_devices_battery")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_devices")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_devices_token_hash")),
    )
    op.add_column("meetings", sa.Column("device_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_meetings_device_id_devices"),
        "meetings",
        "devices",
        ["device_id"],
        ["id"],
        ondelete="SET NULL",
    )
