"""cms 条目增加置顶 / 推荐位

运营需要手动把重点内容放到列表前列或首页推荐区块，之前只有 sort 权重，
无法表达「置顶」语义，也没有可筛选的推荐标记。

Revision ID: 20261206_1300_cms_entry_pin
Revises: 20261206_1200_cms_social
Create Date: 2026-12-06 13:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261206_1300_cms_entry_pin"
down_revision = "20261206_1200_cms_social"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cms_entries",
        sa.Column("is_top", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "cms_entries",
        sa.Column("is_recommended", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index("ix_cms_entries_is_top", "cms_entries", ["is_top"])
    op.create_index("ix_cms_entries_is_recommended", "cms_entries", ["is_recommended"])


def downgrade() -> None:
    op.drop_index("ix_cms_entries_is_recommended", table_name="cms_entries")
    op.drop_index("ix_cms_entries_is_top", table_name="cms_entries")
    op.drop_column("cms_entries", "is_recommended")
    op.drop_column("cms_entries", "is_top")
