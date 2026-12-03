"""会员投稿与站点评论：为 cms_entries 加会员投稿标记，为 cms_comments 加站点/会员归属。

Revision ID: 20261203_1200_cms_member_post
Revises: 20261202_1200_cms_member
Create Date: 2026-12-03 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261203_1200_cms_member_post"
down_revision = "20261202_1200_cms_member"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 评论：归属站点 + 评论人（会员）
    op.add_column(
        "cms_comments",
        sa.Column("site_id", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("cms_comments", sa.Column("member_id", sa.Integer(), nullable=True))
    op.add_column(
        "cms_comments",
        sa.Column("origin", sa.String(20), nullable=False, server_default="guest"),
    )
    op.create_foreign_key(
        "fk_cms_comments_site", "cms_comments", "cms_sites", ["site_id"], ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_cms_comments_member", "cms_comments", "cms_members", ["member_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_cms_comments_site_id", "cms_comments", ["site_id"])
    op.create_index("ix_cms_comments_member_id", "cms_comments", ["member_id"])
    op.create_index("ix_cms_comments_origin", "cms_comments", ["origin"])

    # 内容：标记来源（admin = 后台创建，member = 会员投稿）
    op.add_column("cms_entries", sa.Column("member_id", sa.Integer(), nullable=True))
    op.add_column(
        "cms_entries",
        sa.Column("origin", sa.String(20), nullable=False, server_default="admin"),
    )
    op.create_foreign_key(
        "fk_cms_entries_member", "cms_entries", "cms_members", ["member_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_cms_entries_member_id", "cms_entries", ["member_id"])
    op.create_index("ix_cms_entries_origin", "cms_entries", ["origin"])


def downgrade() -> None:
    op.drop_index("ix_cms_entries_origin", table_name="cms_entries")
    op.drop_index("ix_cms_entries_member_id", table_name="cms_entries")
    op.drop_constraint("fk_cms_entries_member", "cms_entries", type_="foreignkey")
    op.drop_column("cms_entries", "origin")
    op.drop_column("cms_entries", "member_id")

    op.drop_index("ix_cms_comments_origin", table_name="cms_comments")
    op.drop_index("ix_cms_comments_member_id", table_name="cms_comments")
    op.drop_index("ix_cms_comments_site_id", table_name="cms_comments")
    op.drop_constraint("fk_cms_comments_member", "cms_comments", type_="foreignkey")
    op.drop_constraint("fk_cms_comments_site", "cms_comments", type_="foreignkey")
    op.drop_column("cms_comments", "origin")
    op.drop_column("cms_comments", "member_id")
    op.drop_column("cms_comments", "site_id")
