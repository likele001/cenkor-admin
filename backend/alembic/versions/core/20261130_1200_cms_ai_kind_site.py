"""AI Agent 批量类型 + 私有化模型租户隔离

- cms_ai_batch_jobs.kind: Agent 类型（draft/seo/translate/redistribute）
- cms_ai_batch_jobs.channel: redistribute 的目标渠道
- cms_ai_providers.site_id: 租户级密钥隔离（NULL=全局，非空=该站专属）

Revision ID: 20261130_1200_cms_ai_kind_site
Revises: 20261128_1730_site_config_scope
Create Date: 2026-11-30 12:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "20261130_1200_cms_ai_kind_site"
# 挂**公开 head** 而非闭源的 20261104_1200_merge_closed_cms：
# 后者在 .gitignore 里（闭源链合流），公开仓库拿不到它，依赖它会让 clone
# 下来的人 alembic 直接 KeyError，且公开视图出现断链。本迁移只改两张公开表，
# 与闭源链无数据依赖，挂公开 head 即可（scripts/check-migration-graph.py 会校验）。
down_revision: str | None = "20261128_1730_site_config_scope"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "cms_ai_batch_jobs",
        sa.Column("kind", sa.String(20), nullable=False, server_default="draft"),
    )
    # redistribute 批次的目标渠道（wechat/xiaohongshu/...）。其它 kind 为 NULL。
    op.add_column(
        "cms_ai_batch_jobs",
        sa.Column("channel", sa.String(40), nullable=True),
    )
    op.add_column(
        "cms_ai_providers",
        sa.Column("site_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_cms_ai_providers_site_id", "cms_ai_providers", ["site_id"])


def downgrade() -> None:
    op.drop_index("ix_cms_ai_providers_site_id", table_name="cms_ai_providers")
    op.drop_column("cms_ai_providers", "site_id")
    op.drop_column("cms_ai_batch_jobs", "channel")
    op.drop_column("cms_ai_batch_jobs", "kind")
