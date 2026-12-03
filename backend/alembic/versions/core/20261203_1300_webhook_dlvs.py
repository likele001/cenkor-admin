"""system_webhook_deliveries：Webhook 投递流水表

``4ccc945 feat(webhook): 投递日志、失败重试与发布事件补齐`` 加了
``WebhookDelivery`` 模型（``apps/system/webhook_models.py``），但漏了迁移：
老库升级上来时表不存在，后端重试循环每隔几十秒刷一次

    relation "system_webhook_deliveries" does not exist

纯新增表，不影响既有数据，可安全回滚。

Revision ID: 20261203_1300_webhook_dlvs
Revises: 20261203_1200_cms_member_post
Create Date: 2026-12-03 13:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from cenkor_admin.core.compat import alembic_json

revision = "20261203_1300_webhook_dlvs"
down_revision = "20261203_1200_cms_member_post"
branch_labels = None
depends_on = None


def upgrade() -> None:
    JSON_TYPE = alembic_json()
    op.create_table(
        "system_webhook_deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        # 事件唯一 ID：重试不变，下游用它幂等去重
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("webhook_id", sa.Integer(), nullable=True),
        sa.Column("event", sa.String(length=60), nullable=False),
        # 快照：订阅被删/改地址后，历史记录仍能说明当时发给了谁
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("payload", JSON_TYPE(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("response_snippet", sa.String(length=500), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_system_webhook_deliveries"),
    )
    # 重试循环的查询条件：status + next_retry_at
    op.create_index(
        "ix_system_webhook_deliveries_retry",
        "system_webhook_deliveries",
        ["status", "next_retry_at"],
    )
    op.create_index(
        "ix_system_webhook_deliveries_webhook_id",
        "system_webhook_deliveries",
        ["webhook_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_system_webhook_deliveries_webhook_id",
        table_name="system_webhook_deliveries",
    )
    op.drop_index(
        "ix_system_webhook_deliveries_retry",
        table_name="system_webhook_deliveries",
    )
    op.drop_table("system_webhook_deliveries")
