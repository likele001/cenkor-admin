
"""采集改写结果级缓存表

为什么要这张表：改写走 chat 能力（阿里百炼 qwen3.8-flash），输入只有
~700 token（system prompt ~400 + 素材），够不到上游隐式前缀缓存的
1024 token 门槛，实测 5312 次调用命中率 3.7% —— 前缀缓存在这个场景
基本无效。真正的浪费在「同一素材被重复改写」：采集重跑、条目重试、
人工反复点改写，每次都重新生成一遍 2000+ token 的输出。

所以按素材内容哈希缓存「改写结果」：命中直接复用，0 次上游调用。
结果级缓存对输出同样省（输出才是大头），且完全确定性 —— 同一素材
同一模型不该产出两篇稿子。

Revision ID: 20261215_1100_rw_cache
Revises: 20261209_1500_merge_seo
Create Date: 2026-12-15 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261215_1100_rw_cache"
down_revision = "20261209_1400_cms_category_seo"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cms_collect_rewrite_cache",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("summary", sa.String(500), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("keywords", sa.JSON(), nullable=True),
        sa.Column("model", sa.String(80), nullable=False, server_default=""),
        sa.Column("generation_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("content_hash", name="uq_collect_rewrite_hash"),
    )


def downgrade() -> None:
    op.drop_table("cms_collect_rewrite_cache")
