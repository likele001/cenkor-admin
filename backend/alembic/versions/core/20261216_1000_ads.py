"""广告三层模型：Slot 坑位 + Creative 创意（排期内嵌）。

``cms_ad_slots`` 存坑位（对外 code、版式、条数上限、允许类型、兜底策略），
``cms_ad_creatives`` 存创意（content_type + content JSONB，通用字段提列，
排期与权重内嵌在创意行上）。

Revision ID: 20261216_1000_ads
Revises: 20261215_1400_ch_metrics
Create Date: 2026-12-16 10:00:00

注意 revision 名必须 ≤32 字符：alembic_version.version_num 是 varchar(32)，
超了会在「DDL 已执行、写版本号」这一步报 StringDataRightTruncation 并整笔回滚。
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261216_1000_ads"
down_revision = "20261215_1400_ch_metrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cms_ad_slots",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False, server_default=""),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("layout", sa.String(20), nullable=False, server_default="banner"),
        sa.Column("max_items", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "allowed_types",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("fallback_type", sa.String(20), nullable=False, server_default="hidden"),
        sa.Column(
            "fallback_content",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="enabled"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("site_id", "code", name="uq_ad_slots_site_code"),
    )
    op.create_index("ix_ad_slots_site_status", "cms_ad_slots", ["site_id", "status"])

    op.create_table(
        "cms_ad_creatives",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "slot_id",
            sa.BigInteger(),
            sa.ForeignKey("cms_ad_slots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(20), nullable=False, server_default="image"),
        sa.Column(
            "content",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("link_url", sa.String(1000), nullable=False, server_default=""),
        sa.Column("link_target", sa.String(10), nullable=False, server_default="_self"),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("weight", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sort", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="enabled"),
        sa.Column("show_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("show_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("impressions", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("clicks", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index(
        "ix_ad_creatives_slot_status_sort",
        "cms_ad_creatives", ["slot_id", "status", "sort"],
    )
    op.create_index("ix_ad_creatives_site_id", "cms_ad_creatives", ["site_id"])

    # 预置常用坑位（site_id=1）；幂等：已存在则不重复插入。
    # layout / max_items / allowed_types / 尺寸 / 兜底一并写入。
    seed_slots = [
        ("home_carousel", "首页宽屏幻灯", "carousel", 5,
         '["image", "video"]', 1320, 560, "hidden", 10),
        ("article_top", "文章顶部横幅", "banner", 1,
         '["image", "rich_html"]', 1200, 260, "hidden", 20),
        ("sidebar", "侧边栏广告", "banner", 1,
         '["image", "text_link"]', 300, 250, "hidden", 30),
        ("footer_banner", "页脚横幅", "banner", 1,
         '["image", "rich_html"]', 1200, 200, "hidden", 40),
    ]
    bind = op.get_bind()
    for code, name, layout, max_items, allowed, width, height, fallback, sort in seed_slots:
        exists = bind.execute(
            sa.text("SELECT 1 FROM cms_ad_slots WHERE site_id = 1 AND code = :k"),
            {"k": code},
        ).first()
        if not exists:
            bind.execute(
                sa.text(
                    "INSERT INTO cms_ad_slots "
                    "(site_id, code, name, description, layout, max_items, allowed_types, "
                    "width, height, fallback_type, fallback_content, status, sort, created_at, updated_at) "
                    "VALUES (1, :k, :n, '', :layout, :max_items, CAST(:allowed AS jsonb), "
                    ":w, :h, :fallback, '{}'::jsonb, 'enabled', :sort, now(), now())"
                ),
                {
                    "k": code,
                    "n": name,
                    "layout": layout,
                    "max_items": max_items,
                    "allowed": allowed,
                    "w": width,
                    "h": height,
                    "fallback": fallback,
                    "sort": sort,
                },
            )


def downgrade() -> None:
    op.drop_index("ix_ad_creatives_site_id", table_name="cms_ad_creatives")
    op.drop_index("ix_ad_creatives_slot_status_sort", table_name="cms_ad_creatives")
    op.drop_table("cms_ad_creatives")
    op.drop_index("ix_ad_slots_site_status", table_name="cms_ad_slots")
    op.drop_table("cms_ad_slots")
