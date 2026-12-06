"""cms 分发渠道补充：抖音 / 小红书（social 类型）

这两类平台没有对个人开放的内容发布接口，系统只生成成品文案，发布由人完成。
渠道行只是让「分发渠道」页能看到并触发生成，不会被误认为自动发帖。

Revision ID: 20261206_1200_cms_social
Revises: 20261203_1300_webhook_dlvs
Create Date: 2026-12-06 12:00:00
"""

from __future__ import annotations

from alembic import op

revision = "20261206_1200_cms_social"
down_revision = "20261203_1300_webhook_dlvs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO cms_publish_channels
            (site_id, channel_key, name, channel_type, enabled, is_default, config)
        VALUES
            (1, 'douyin', '抖音', 'social', true, false, '{"target":"douyin"}'::jsonb),
            (1, 'xiaohongshu', '小红书', 'social', true, false, '{"target":"xiaohongshu"}'::jsonb)
        ON CONFLICT (channel_key) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM cms_publish_channels WHERE channel_key IN ('douyin','xiaohongshu')"
    )
