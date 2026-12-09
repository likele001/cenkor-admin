"""AI 轮换路由 + 服务商路径覆盖

两件事：

1. ``cms_ai_providers.paths``：允许按能力覆盖请求路径。天翼星辰视觉的路径是
   ``/aipaas/mllm/v1/telemm30b/completions``，既不叫 ``/chat/completions``
   也不在 ``/v1`` 下，只靠 base_url 表达不了；生图与视频同理（异步提交）。
2. ``cms_ai_routes``：同一能力可挂多家服务商轮换。之所以不改造
   ``cms_ai_capabilities``（以 capability 作主键），是因为那张表承载
   「当前生效配置」的单例语义，改成多行要动所有读取方。路由作为附加候选
   叠加：没有路由时行为与改造前完全一致，可以先加一条灰度。

Revision ID: 20261209_1200_cms_ai_routes
Revises: 20261206_1300_cms_entry_pin
Create Date: 2026-12-09 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261209_1200_cms_ai_routes"
down_revision = "20261206_1300_cms_entry_pin"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column("cms_ai_providers", sa.Column("paths", _JSON, nullable=True))

    op.create_table(
        "cms_ai_routes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("capability", sa.String(length=32), nullable=False),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("params", _JSON, nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("site_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True
        ),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["provider_id"], ["cms_ai_providers.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_cms_ai_routes_capability", "cms_ai_routes", ["capability"])
    op.create_index("ix_cms_ai_routes_provider_id", "cms_ai_routes", ["provider_id"])
    op.create_index("ix_cms_ai_routes_site_id", "cms_ai_routes", ["site_id"])
    op.create_index("ix_cms_ai_routes_cap_prio", "cms_ai_routes", ["capability", "priority"])


def downgrade() -> None:
    op.drop_index("ix_cms_ai_routes_cap_prio", table_name="cms_ai_routes")
    op.drop_index("ix_cms_ai_routes_site_id", table_name="cms_ai_routes")
    op.drop_index("ix_cms_ai_routes_provider_id", table_name="cms_ai_routes")
    op.drop_index("ix_cms_ai_routes_capability", table_name="cms_ai_routes")
    op.drop_table("cms_ai_routes")
    op.drop_column("cms_ai_providers", "paths")
