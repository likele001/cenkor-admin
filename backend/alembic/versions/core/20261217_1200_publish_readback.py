"""发布任务回读校验字段（P0-4）

``cms_publish_jobs`` 增加回读结果：

- ``readback_status``：ok / mismatch / failed / skipped / pending
- ``readback_note``：未通过原因码与人话说明（截断文本）

重试次数沿用既有 ``attempts``，重试上限沿用 ``publish.MAX_ATTEMPTS``，不重复加列。

Revision ID: 20261217_1200_publish_readback
Revises: 20261216_1000_ads
Create Date: 2026-12-17 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261217_1200_publish_readback"
down_revision = "20261216_1000_ads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cms_publish_jobs",
        sa.Column(
            "readback_status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
    )
    op.add_column(
        "cms_publish_jobs",
        sa.Column("readback_note", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cms_publish_jobs", "readback_note")
    op.drop_column("cms_publish_jobs", "readback_status")
