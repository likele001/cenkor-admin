"""渠道效果日表：外部平台内容数据回流

内容发到抖音、小红书、公众号之后，平台后台才给得到曝光、播放、点赞、
评论、分享、收藏、涨粉这些数字。原来的 cms_entry_stats_daily 是网页行为
口径（pv/uv/读完率/停留），曝光不等于 PV，互动率在那张表里没位置，硬塞
会把两边口径搅在一起且不可拆。所以单开一张「平台 × 内容 × 日」。

entry_id 用 0 表示账号级汇总行：PostgreSQL 唯一约束不把两个 NULL 当重复，
用 NULL 会让账号级数据每导入一次多插一行。

Revision ID: 20261215_1400_ch_metrics
Revises: 20261215_1100_rw_cache
Create Date: 2026-12-15 14:00:00

注意 revision 名必须 ≤32 字符：alembic_version.version_num 是
varchar(32)，超了会在「DDL 已执行、写版本号」这一步报
StringDataRightTruncation 并整笔回滚。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261215_1400_ch_metrics"
down_revision = "20261215_1100_rw_cache"
branch_labels = None
depends_on = None

_METRIC_COLUMNS = (
    "impressions",
    "views",
    "clicks",
    "likes",
    "comments",
    "shares",
    "saves",
    "follows",
    "conversions",
)


def upgrade() -> None:
    op.create_table(
        "cms_channel_metrics_daily",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("platform", sa.String(32), nullable=False),
        sa.Column("entry_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column("external_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("stat_date", sa.Date(), nullable=False),
        *[sa.Column(c, sa.Integer(), nullable=False, server_default="0") for c in _METRIC_COLUMNS],
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
        sa.Column(
            "synced_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "site_id",
            "platform",
            "entry_id",
            "stat_date",
            name="uq_channel_metrics_daily",
        ),
    )
    op.create_index(
        "ix_channel_metrics_site_platform_date",
        "cms_channel_metrics_daily",
        ["site_id", "platform", "stat_date"],
    )
    op.create_index(
        "ix_channel_metrics_entry_date",
        "cms_channel_metrics_daily",
        ["entry_id", "stat_date"],
    )


def downgrade() -> None:
    op.drop_index("ix_channel_metrics_entry_date", table_name="cms_channel_metrics_daily")
    op.drop_index(
        "ix_channel_metrics_site_platform_date", table_name="cms_channel_metrics_daily"
    )
    op.drop_table("cms_channel_metrics_daily")
