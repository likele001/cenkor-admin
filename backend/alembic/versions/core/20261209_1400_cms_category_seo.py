"""栏目 SEO 字段 + 分发渠道按站点唯一

两处 ORM 变更需要落库：

1. ``cms_categories.description`` / ``seo``：栏目页要用栏目自己的简介和
   title/description/keywords 做 SEO，缺这两列时列表页只能拼通用文案，
   分站/分栏目的收录标题全都一样。
2. ``cms_publish_channels`` 的唯一约束由 ``channel_key`` 改为
   ``(site_id, channel_key)``：渠道按站点隔离后，每个站点都要有自己的
   site / webhook / douyin 等默认渠道，旧的全局唯一约束会让第二个站点
   种默认渠道时直接 IntegrityError。

本机库此前已手工补过这两处，所以升级逻辑按「不存在才建、定义不对才重建」
来写，重复执行不报错。

Revision ID: 20261209_1400_cms_category_seo
Revises: 20261209_1200_cms_ai_routes
Create Date: 2026-12-09 17:55:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "20261209_1400_cms_category_seo"
down_revision = "20261209_1200_cms_ai_routes"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

_UQ_NAME = "uq_publish_channel_key"
_UQ_COLS = ["site_id", "channel_key"]


def _unique_columns(insp: sa.Inspector, table: str) -> dict[str, list[str]]:
    """收集唯一约束与唯一索引的列组合（两者在库里表现不同，都要看）。"""
    out: dict[str, list[str]] = {}
    for uc in insp.get_unique_constraints(table):
        if uc.get("name"):
            out[uc["name"]] = list(uc.get("column_names") or [])
    for idx in insp.get_indexes(table):
        if idx.get("unique") and idx.get("name"):
            out[idx["name"]] = list(idx.get("column_names") or [])
    return out


def upgrade() -> None:
    insp = inspect(op.get_bind())

    cols = {c["name"] for c in insp.get_columns("cms_categories")}
    if "description" not in cols:
        op.add_column("cms_categories", sa.Column("description", sa.Text(), nullable=True))
    if "seo" not in cols:
        op.add_column("cms_categories", sa.Column("seo", _JSON, nullable=True))

    uniques = _unique_columns(insp, "cms_publish_channels")
    if uniques.get(_UQ_NAME) != _UQ_COLS:
        if _UQ_NAME in uniques:
            op.drop_constraint(_UQ_NAME, "cms_publish_channels", type_="unique")
        op.create_unique_constraint(_UQ_NAME, "cms_publish_channels", _UQ_COLS)


def downgrade() -> None:
    insp = inspect(op.get_bind())

    uniques = _unique_columns(insp, "cms_publish_channels")
    if uniques.get(_UQ_NAME) == _UQ_COLS:
        op.drop_constraint(_UQ_NAME, "cms_publish_channels", type_="unique")
        # 回退到全局唯一；若已有多个站点种了同名渠道，这一步会失败，
        # 属于预期（降级前需自行清理重复渠道）。
        op.create_unique_constraint(_UQ_NAME, "cms_publish_channels", ["channel_key"])

    cols = {c["name"] for c in insp.get_columns("cms_categories")}
    if "seo" in cols:
        op.drop_column("cms_categories", "seo")
    if "description" in cols:
        op.drop_column("cms_categories", "description")
