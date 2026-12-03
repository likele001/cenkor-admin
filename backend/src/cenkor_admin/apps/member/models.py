"""会员中心 ORM 模型。

所有表都带 ``site_id``，并注册进 ``core.site_scope.scoped_models()``：
- 查询自动按当前站点过滤，避免 A 站会员串到 B 站；
- 新建对象自动补 site_id，不会写出「幽灵会员」。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from cenkor_admin.core.compat import json_column
from cenkor_admin.core.db import Base


class Member(Base):
    """站点会员（前台用户）。与后台 ``users`` 完全分离。"""

    __tablename__ = "cms_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    username: Mapped[str] = mapped_column(String(60), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    nickname: Mapped[str | None] = mapped_column(String(80), nullable=True)
    avatar: Mapped[str | None] = mapped_column(String(500), nullable=True)
    gender: Mapped[str] = mapped_column(String(10), default="unknown", server_default="unknown")
    birthday: Mapped[date | None] = mapped_column(Date, nullable=True)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    level_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    points: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    registered_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("site_id", "username", name="uq_cms_member_site_username"),
        UniqueConstraint("site_id", "phone", name="uq_cms_member_site_phone"),
        UniqueConstraint("site_id", "email", name="uq_cms_member_site_email"),
        Index("ix_cms_members_site_status", "site_id", "status"),
        Index("ix_cms_members_site_level", "site_id", "level_id"),
    )


class MemberLevel(Base):
    """会员等级 / VIP 规则。"""

    __tablename__ = "cms_member_levels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    slug: Mapped[str] = mapped_column(String(60), nullable=False)
    sort: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 达到该积分自动升级（0 = 无门槛，注册即入）
    min_points: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 付费会员价格（分）。0 表示免费等级。
    price_cents: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 折扣百分比，100 = 不打折，90 = 九折
    discount_percent: Mapped[int] = mapped_column(Integer, default=100, server_default="100")
    benefits: Mapped[list[str] | None] = mapped_column(json_column(), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("site_id", "slug", name="uq_cms_member_level_site_slug"),
    )


class MemberAddress(Base):
    """收货地址（内容站可留空不用，电商站直接可用）。"""

    __tablename__ = "cms_member_addresses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False, index=True
    )
    receiver: Mapped[str] = mapped_column(String(60), nullable=False)
    phone: Mapped[str] = mapped_column(String(30), nullable=False)
    province: Mapped[str | None] = mapped_column(String(60), nullable=True)
    city: Mapped[str | None] = mapped_column(String(60), nullable=True)
    district: Mapped[str | None] = mapped_column(String(60), nullable=True)
    detail: Mapped[str] = mapped_column(String(300), nullable=False)
    postcode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MemberPointLog(Base):
    """积分流水（获得 / 消耗）。"""

    __tablename__ = "cms_member_point_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False, index=True
    )
    change: Mapped[int] = mapped_column(Integer, nullable=False)
    balance: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(30), default="manual", server_default="manual")
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_cms_member_point_logs_member_time", "member_id", "created_at"),)


class MemberLoginLog(Base):
    """登录 / 操作安全日志。"""

    __tablename__ = "cms_member_login_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="success", server_default="success")
    action: Mapped[str] = mapped_column(String(30), default="login", server_default="login")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_cms_member_login_logs_member_time", "member_id", "created_at"),)


class MemberFavorite(Base):
    """内容收藏。"""

    __tablename__ = "cms_member_favorites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    member_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entry_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(30), default="article", server_default="article")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    cover: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("member_id", "url", name="uq_cms_member_favorite_url"),
    )


class MemberMessage(Base):
    """站内信。``member_id`` 为空表示站点广播。"""

    __tablename__ = "cms_member_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    site_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("cms_sites.id", ondelete="RESTRICT"),
        nullable=False,
        default=1,
        index=True,
    )
    member_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("cms_members.id", ondelete="CASCADE"), nullable=True, index=True
    )
    category: Mapped[str] = mapped_column(String(30), default="system", server_default="system")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_cms_member_messages_member_read", "member_id", "is_read"),
    )


MEMBER_MODELS: tuple[type, ...] = (
    Member,
    MemberLevel,
    MemberAddress,
    MemberPointLog,
    MemberLoginLog,
    MemberFavorite,
    MemberMessage,
)

__all__ = [
    "MEMBER_MODELS",
    "Member",
    "MemberAddress",
    "MemberFavorite",
    "MemberLevel",
    "MemberLoginLog",
    "MemberMessage",
    "MemberPointLog",
]