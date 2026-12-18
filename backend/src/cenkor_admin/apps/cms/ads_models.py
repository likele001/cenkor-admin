"""广告三层模型：Slot 坑位 / Creative 创意 / 内嵌排期。

三个概念分开住，页面改版时广告配置不用重做：

- ``cms_ad_slots``（Slot）：页面上认得的一个坑位。对外只用 ``code``
  （如 ``home_carousel``），前端模板写死 code，后端怎么改主键、换库、重建
  数据都不影响页面。code 一旦上线不可修改，只允许新建。
  位上定义版式、最多放几条（``max_items``）、允许哪些内容类型（``allowed_types``）、
  建议尺寸与兜底策略。
- ``cms_ad_creatives``（Creative）：填进坑里的一条具体内容。``content_type``
  存类型，``content`` 用 JSONB 存该类型的完整结构；只被某一类型使用的字段
  进 JSON，需要被 SQL 筛选 / 排序 / 统计的字段提成真正的列（跳转、尺寸、
  权重、排序、状态、排期、计数）。
- 排期（开始 / 结束时间、权重、状态）一期内嵌在创意表，不单独建投放计划表：
  一个坑位同一时间只放一组素材，绝大多数场景是“换素材”，不是多计划竞价。
  等出现地域 / 人群定向、A/B 分流、预算控制时，再把排期迁到独立计划表，
  创意挂到计划下，前端契约不变。

内容类型 ``content_type``：

- ``image``        图片：``{ url, alt, width?, height?, caption? }``
- ``rich_html``    富媒体 HTML：``{ html, css? }``（html 入库前白名单净化）
- ``video``        视频：``{ url, poster?, autoplay?, muted? }``
- ``text_link``    文字链接：``{ text, color? }``
- ``third_party``  第三方 iframe：``{ iframe_url, sandbox, height?, title? }``，
  只走 sandbox 隔离，后台不开放裸 JS 输入。
- ``structured_json`` 结构化 JSON：``{ data }``，由前端按模板渲染。

不在本期范围：广告主自助开户 / 充值 / 结算、实时竞价与出价排序、
素材版权与法务审批流（一期只做平台内上下架）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from cenkor_admin.core.db import Base

#: 创意内容类型白名单（service 层校验，DB 层只存字符串）
CONTENT_TYPES = (
    "image",
    "rich_html",
    "video",
    "text_link",
    "third_party",
    "structured_json",
)

#: 坑位版式：决定前台取几条、怎么排
SLOT_LAYOUTS = (
    "single_image",   # 单图 / 单条，取第一条
    "carousel",       # 轮播，取前 N 条
    "banner",         # 横幅
    "rich_html",      # 富媒体区块
    "video",          # 视频位
    "text_links",     # 一组文字链接
)

#: 兜底策略：位上无可用创意时的处理
FALLBACK_TYPES = ("hidden", "default_image", "rich_html")

#: 上下架状态
STATUSES = ("enabled", "disabled")

#: 跳转目标
LINK_TARGETS = ("_self", "_blank")

#: 第三方 iframe sandbox 允许授予的权限白名单（默认最严，不授任何权限）
SANDBOX_TOKENS = (
    "",
    "allow-scripts",
    "allow-same-origin",
    "allow-scripts allow-same-origin",
    "allow-popups",
    "allow-scripts allow-popups",
)


class AdSlot(Base):
    """广告位：页面上的一个可投放坑位。"""

    __tablename__ = "cms_ad_slots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    site_id: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
    #: 对外标识，前端模板写死；上线后不可改
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    #: 版式：single_image / carousel / banner / rich_html / video / text_links
    layout: Mapped[str] = mapped_column(String(20), nullable=False, default="banner")
    #: 位上最多投放几条创意；single_image 应为 1
    max_items: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: 允许的内容类型白名单，空数组 = 不限；如 ["image", "rich_html"]
    allowed_types: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: 兜底策略：hidden / default_image / rich_html
    fallback_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="hidden"
    )
    #: 兜底内容，结构与创意 content 同构，可空
    fallback_content: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="enabled")
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("site_id", "code", name="uq_ad_slots_site_code"),
        Index("ix_ad_slots_site_status", "site_id", "status"),
    )


class AdCreative(Base):
    """广告创意：挂在某个坑位下的一条投放内容。"""

    __tablename__ = "cms_ad_creatives"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    site_id: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
    slot_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("cms_ad_slots.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    #: 内容类型，见模块顶部 CONTENT_TYPES
    content_type: Mapped[str] = mapped_column(String(20), nullable=False, default="image")
    #: 类型专属结构，只被本类型使用的字段都放这里
    content: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )

    # ---- 通用列：需要被 SQL 筛选 / 排序 / 统计，提成真正的列 ----
    link_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    link_target: Mapped[str] = mapped_column(String(10), nullable=False, default="_self")
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: 权重，越大越靠前；权重相同则前台随机
    weight: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: 同权重下的先后顺序
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="enabled")
    # 排期（一期内嵌）
    show_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    show_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 效果统计
    impressions: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    clicks: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_ad_creatives_slot_status_sort", "slot_id", "status", "sort"),
        Index("ix_ad_creatives_site_id", "site_id"),
    )
