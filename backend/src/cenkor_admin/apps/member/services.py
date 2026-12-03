"""会员中心公共逻辑：当前会员解析、积分、等级、日志。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, Request
from jose import JWTError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.member import models
from cenkor_admin.apps.member.security import decode_member_token, read_member_token
from cenkor_admin.core.security import hash_password
from cenkor_admin.core.site_scope import current_site_id

CHECKIN_POINTS = 5


def site_id_or_default() -> int:
    return current_site_id() or 1


def client_ip(request: Request) -> str | None:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    if request.client:
        return request.client.host[:64]
    return None


async def load_member_from_request(
    request: Request, db: AsyncSession
) -> models.Member | None:
    """解析 cookie 里的会员 token，失败一律返回 None（页面用）。"""
    token = read_member_token(request)
    if not token:
        return None
    try:
        payload = decode_member_token(token)
    except JWTError:
        return None
    sid = site_id_or_default()
    try:
        if int(payload.get("site_id") or 0) != sid:
            return None
        member_id = int(payload["sub"])
    except (TypeError, ValueError, KeyError):
        return None
    member = (
        await db.execute(
            select(models.Member).where(
                models.Member.id == member_id,
                models.Member.deleted_at.is_(None),
            )
        )
    ).scalars().first()
    if member is None or member.status != "active":
        return None
    if int(payload.get("tv") or 0) != int(member.token_version or 0):
        return None
    return member


async def get_current_member(request: Request, db: AsyncSession) -> models.Member:
    """API 用：未登录直接 401。"""
    member = await load_member_from_request(request, db)
    if member is None:
        raise HTTPException(status_code=401, detail="请先登录会员账号")
    return member


async def default_level(db: AsyncSession) -> models.MemberLevel | None:
    rows = (
        await db.execute(
            select(models.MemberLevel)
            .where(models.MemberLevel.status == "active")
            .order_by(models.MemberLevel.is_default.desc(), models.MemberLevel.min_points.asc())
        )
    ).scalars().all()
    return rows[0] if rows else None


async def recalc_level(db: AsyncSession, member: models.Member) -> models.MemberLevel | None:
    """按积分匹配最高可进入的等级；没有等级配置时返回 None。"""
    levels = (
        await db.execute(
            select(models.MemberLevel)
            .where(models.MemberLevel.status == "active")
            .order_by(models.MemberLevel.min_points.desc())
        )
    ).scalars().all()
    if not levels:
        return None
    target = None
    for level in levels:
        if int(member.points or 0) >= int(level.min_points or 0):
            target = level
            break
    if target is None:
        target = levels[-1]
    if member.level_id != target.id:
        member.level_id = target.id
    return target


async def level_of(db: AsyncSession, member: models.Member) -> models.MemberLevel | None:
    if member.level_id:
        level = await db.get(models.MemberLevel, member.level_id)
        if level is not None:
            return level
    return await default_level(db)


async def award_points(
    db: AsyncSession,
    member: models.Member,
    change: int,
    *,
    kind: str = "manual",
    reason: str | None = None,
) -> int:
    """加减积分并记流水，返回最新余额。"""
    new_balance = max(0, int(member.points or 0) + int(change))
    member.points = new_balance
    db.add(
        models.MemberPointLog(
            site_id=member.site_id,
            member_id=member.id,
            change=int(change),
            balance=new_balance,
            kind=kind,
            reason=reason,
        )
    )
    await recalc_level(db, member)
    return new_balance


def add_log(
    db: AsyncSession,
    member: models.Member,
    request: Request,
    *,
    action: str = "login",
    status: str = "success",
) -> None:
    db.add(
        models.MemberLoginLog(
            site_id=member.site_id,
            member_id=member.id,
            ip=client_ip(request),
            user_agent=(request.headers.get("user-agent") or "")[:300] or None,
            action=action,
            status=status,
        )
    )


async def has_checked_in_today(db: AsyncSession, member_id: int) -> bool:
    since = datetime.now(UTC) - timedelta(hours=24)
    row = (
        await db.execute(
            select(models.MemberPointLog.id).where(
                models.MemberPointLog.member_id == member_id,
                models.MemberPointLog.kind == "checkin",
                models.MemberPointLog.created_at >= since,
            )
        )
    ).first()
    return row is not None


async def find_member_by_identifier(
    db: AsyncSession, identifier: str
) -> models.Member | None:
    ident = (identifier or "").strip()
    if not ident:
        return None
    return (
        await db.execute(
            select(models.Member).where(
                models.Member.deleted_at.is_(None),
                or_(
                    models.Member.username == ident,
                    models.Member.phone == ident,
                    models.Member.email == ident,
                ),
            )
        )
    ).scalars().first()


async def create_member(
    db: AsyncSession,
    request: Request,
    *,
    username: str,
    password: str,
    phone: str | None = None,
    email: str | None = None,
    nickname: str | None = None,
) -> models.Member:
    """注册新会员；校验失败抛 ValueError（调用方转 400 / 页面提示）。"""
    username = (username or "").strip()
    if not (3 <= len(username) <= 40) or any(ch.isspace() for ch in username):
        raise ValueError("用户名需 3-40 位且不能包含空格")
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")
    phone = (phone or "").strip()[:30] or None
    email = (email or "").strip()[:160] or None
    conditions = [models.Member.username == username]
    if phone:
        conditions.append(models.Member.phone == phone)
    if email:
        conditions.append(models.Member.email == email)
    exists = (
        await db.execute(
            select(models.Member.id).where(
                models.Member.deleted_at.is_(None), or_(*conditions)
            )
        )
    ).first()
    if exists:
        raise ValueError("用户名、手机号或邮箱已被注册")

    member = models.Member(
        site_id=site_id_or_default(),
        username=username,
        phone=phone,
        email=email,
        nickname=(nickname or "").strip()[:80] or username,
        password_hash=hash_password(password),
        registered_ip=client_ip(request),
    )
    db.add(member)
    await db.flush()
    level = await default_level(db)
    if level is not None:
        member.level_id = level.id
    await recalc_level(db, member)
    add_log(db, member, request, action="register")
    return member


def member_brief(member: models.Member, level: models.MemberLevel | None = None) -> dict[str, Any]:
    return {
        "id": member.id,
        "username": member.username,
        "nickname": member.nickname or member.username,
        "avatar": member.avatar,
        "gender": member.gender,
        "birthday": member.birthday.isoformat() if member.birthday else None,
        "bio": member.bio,
        "phone": member.phone,
        "email": member.email,
        "points": member.points,
        "status": member.status,
        "level_id": member.level_id,
        "level": (
            {
                "id": level.id,
                "name": level.name,
                "slug": level.slug,
                "discount_percent": level.discount_percent,
                "benefits": level.benefits or [],
                "price_cents": level.price_cents,
            }
            if level
            else None
        ),
        "last_login_at": member.last_login_at.isoformat() if member.last_login_at else None,
        "created_at": member.created_at.isoformat() if member.created_at else None,
    }
