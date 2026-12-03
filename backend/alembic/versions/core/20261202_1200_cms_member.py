"""CMS 站点会员中心：会员、等级、地址、积分、登录日志、收藏、站内信。

Revision ID: 20261202_1200_cms_member
Revises: 20261130_1200_cms_ai_kind_site
Create Date: 2026-12-02 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from cenkor_admin.core.compat import alembic_json

revision = "20261202_1200_cms_member"
down_revision = "20261130_1200_cms_ai_kind_site"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cms_member_levels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("slug", sa.String(60), nullable=False),
        sa.Column("sort", sa.Integer(), server_default="0", nullable=False),
        sa.Column("min_points", sa.Integer(), server_default="0", nullable=False),
        sa.Column("price_cents", sa.Integer(), server_default="0", nullable=False),
        sa.Column("discount_percent", sa.Integer(), server_default="100", nullable=False),
        sa.Column("benefits", alembic_json(), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("site_id", "slug", name="uq_cms_member_level_site_slug"),
    )
    op.create_index("ix_cms_member_levels_site_id", "cms_member_levels", ["site_id"])

    op.create_table(
        "cms_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("username", sa.String(60), nullable=False),
        sa.Column("phone", sa.String(30), nullable=True),
        sa.Column("email", sa.String(160), nullable=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("nickname", sa.String(80), nullable=True),
        sa.Column("avatar", sa.String(500), nullable=True),
        sa.Column("gender", sa.String(10), server_default="unknown", nullable=False),
        sa.Column("birthday", sa.Date(), nullable=True),
        sa.Column("bio", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("level_id", sa.Integer(), nullable=True),
        sa.Column("points", sa.Integer(), server_default="0", nullable=False),
        sa.Column("token_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_ip", sa.String(64), nullable=True),
        sa.Column("registered_ip", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("site_id", "username", name="uq_cms_member_site_username"),
        sa.UniqueConstraint("site_id", "phone", name="uq_cms_member_site_phone"),
        sa.UniqueConstraint("site_id", "email", name="uq_cms_member_site_email"),
    )
    op.create_index("ix_cms_members_site_id", "cms_members", ["site_id"])
    op.create_index("ix_cms_members_site_status", "cms_members", ["site_id", "status"])
    op.create_index("ix_cms_members_site_level", "cms_members", ["site_id", "level_id"])

    op.create_table(
        "cms_member_addresses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("receiver", sa.String(60), nullable=False),
        sa.Column("phone", sa.String(30), nullable=False),
        sa.Column("province", sa.String(60), nullable=True),
        sa.Column("city", sa.String(60), nullable=True),
        sa.Column("district", sa.String(60), nullable=True),
        sa.Column("detail", sa.String(300), nullable=False),
        sa.Column("postcode", sa.String(20), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cms_member_addresses_site_id", "cms_member_addresses", ["site_id"])
    op.create_index("ix_cms_member_addresses_member_id", "cms_member_addresses", ["member_id"])

    op.create_table(
        "cms_member_point_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("change", sa.Integer(), nullable=False),
        sa.Column("balance", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(30), server_default="manual", nullable=False),
        sa.Column("reason", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cms_member_point_logs_site_id", "cms_member_point_logs", ["site_id"])
    op.create_index("ix_cms_member_point_logs_member_id", "cms_member_point_logs", ["member_id"])
    op.create_index(
        "ix_cms_member_point_logs_member_time", "cms_member_point_logs", ["member_id", "created_at"]
    )

    op.create_table(
        "cms_member_login_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(300), nullable=True),
        sa.Column("status", sa.String(20), server_default="success", nullable=False),
        sa.Column("action", sa.String(30), server_default="login", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cms_member_login_logs_site_id", "cms_member_login_logs", ["site_id"])
    op.create_index("ix_cms_member_login_logs_member_id", "cms_member_login_logs", ["member_id"])
    op.create_index(
        "ix_cms_member_login_logs_member_time", "cms_member_login_logs", ["member_id", "created_at"]
    )

    op.create_table(
        "cms_member_favorites",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("member_id", sa.Integer(), sa.ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entry_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(30), server_default="article", nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("cover", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("member_id", "url", name="uq_cms_member_favorite_url"),
    )
    op.create_index("ix_cms_member_favorites_site_id", "cms_member_favorites", ["site_id"])
    op.create_index("ix_cms_member_favorites_member_id", "cms_member_favorites", ["member_id"])

    op.create_table(
        "cms_member_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_id", sa.Integer(), sa.ForeignKey("cms_sites.id", ondelete="RESTRICT"), nullable=False),
        sa.Column(
            "member_id",
            sa.Integer(),
            sa.ForeignKey("cms_members.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("category", sa.String(30), server_default="system", nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("link", sa.String(500), nullable=True),
        sa.Column("is_read", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_cms_member_messages_site_id", "cms_member_messages", ["site_id"])
    op.create_index("ix_cms_member_messages_member_id", "cms_member_messages", ["member_id"])
    op.create_index(
        "ix_cms_member_messages_member_read", "cms_member_messages", ["member_id", "is_read"]
    )


def downgrade() -> None:
    op.drop_table("cms_member_messages")
    op.drop_table("cms_member_favorites")
    op.drop_table("cms_member_login_logs")
    op.drop_table("cms_member_point_logs")
    op.drop_table("cms_member_addresses")
    op.drop_table("cms_members")
    op.drop_table("cms_member_levels")
