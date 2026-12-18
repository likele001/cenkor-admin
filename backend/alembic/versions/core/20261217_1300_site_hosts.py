"""站点额外绑定域名白名单（P0-5）

``cms_sites`` 增加 ``allowed_hosts``：除主域名 ``domain`` 外，该站点可绑定的
别名 / 候选主机列表（不含协议与端口，小写）。Host 白名单开关开启后，中间件按
``domain`` + ``allowed_hosts`` 判定请求是否命中站点。

Revision ID: 20261217_1300_site_hosts
Revises: 20261217_1200_publish_readback
Create Date: 2026-12-17 13:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261217_1300_site_hosts"
down_revision = "20261217_1200_publish_readback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cms_sites",
        sa.Column(
            "allowed_hosts",
            postgresql.JSONB(),
            nullable=True,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("cms_sites", "allowed_hosts")
