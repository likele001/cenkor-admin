"""角色-站点授权关联表（P1-4b）

``rbac_role_sites``：一个角色可被限定在指定站点集合内。配合开关
``CMS_SITE_BIND_ENFORCED``（默认关闭）：开启后非超管只能访问其角色授权站点，
当前站点不在集合内 → 403 越站拦截。

Revision ID: 20261218_1000_role_sites
Revises: 20261217_1300_site_hosts
Create Date: 2026-12-18 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "20261218_1000_role_sites"
down_revision = "20261217_1300_site_hosts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rbac_role_sites",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("role_id", sa.Integer(), nullable=False, index=True),
        sa.Column("site_id", sa.Integer(), nullable=False, index=True),
        sa.ForeignKeyConstraint(["role_id"], ["rbac_roles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["site_id"], ["cms_sites.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("role_id", "site_id", name="uq_role_site"),
    )


def downgrade() -> None:
    op.drop_table("rbac_role_sites")
