"""会员中心公开 JSON API（无需后台权限，Cookie 身份）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.member import models, services
from cenkor_admin.apps.member.security import (
    clear_member_cookie,
    create_member_token,
    set_member_cookie,
)
from cenkor_admin.core.db import get_db
from cenkor_admin.core.security import hash_password, verify_password

router = APIRouter()


class RegisterIn(BaseModel):
    username: str
    password: str = Field(min_length=6, max_length=64)
    password2: str | None = None
    phone: str | None = None
    email: str | None = None
    nickname: str | None = None


class LoginIn(BaseModel):
    identifier: str
    password: str


class ProfileIn(BaseModel):
    nickname: str | None = None
    avatar: str | None = None
    gender: str | None = None
    birthday: str | None = None
    bio: str | None = None
    phone: str | None = None
    email: str | None = None


class PasswordIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=6, max_length=64)


class AddressIn(BaseModel):
    receiver: str
    phone: str
    province: str | None = None
    city: str | None = None
    district: str | None = None
    detail: str
    postcode: str | None = None
    is_default: bool = False


class FavoriteIn(BaseModel):
    title: str
    url: str
    entry_id: int | None = None
    kind: str = "article"
    cover: str | None = None


def _clean(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text[:limit] or None


@router.post("/register")
async def register(
    payload: RegisterIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if payload.password2 is not None and payload.password != payload.password2:
        raise HTTPException(400, "两次输入的密码不一致")
    try:
        member = await services.create_member(
            db,
            request,
            username=payload.username,
            password=payload.password,
            phone=payload.phone,
            email=payload.email,
            nickname=payload.nickname,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    set_member_cookie(response, token, request)
    return {"ok": True, "member": services.member_brief(member, await services.level_of(db, member))}


@router.post("/login")
async def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.find_member_by_identifier(db, payload.identifier)
    if member is None or not verify_password(payload.password, member.password_hash):
        raise HTTPException(401, "账号或密码不正确")
    if member.status != "active":
        raise HTTPException(403, "账号已被停用，请联系管理员")
    member.last_login_at = datetime.now(services.UTC)
    member.last_login_ip = services.client_ip(request)
    services.add_log(db, member, request, action="login")
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    set_member_cookie(response, token, request)
    return {"ok": True, "member": services.member_brief(member, await services.level_of(db, member))}


@router.post("/logout")
async def logout(response: Response, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    clear_member_cookie(response)
    return {"ok": True}


@router.get("/me")
async def me(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    return {"ok": True, "member": services.member_brief(member, await services.level_of(db, member))}


@router.patch("/profile")
async def update_profile(
    payload: ProfileIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    if payload.nickname is not None:
        member.nickname = _clean(payload.nickname, 80)
    if payload.avatar is not None:
        member.avatar = _clean(payload.avatar, 500)
    if payload.gender is not None and payload.gender in {"unknown", "male", "female"}:
        member.gender = payload.gender
    if payload.birthday is not None:
        try:
            member.birthday = date.fromisoformat(payload.birthday) if payload.birthday else None
        except ValueError as exc:
            raise HTTPException(400, "生日格式应为 YYYY-MM-DD") from exc
    if payload.bio is not None:
        member.bio = _clean(payload.bio, 500)

    for field_name in ("phone", "email"):
        new_value = getattr(payload, field_name)
        if new_value is None:
            continue
        value = _clean(new_value, 30 if field_name == "phone" else 160)
        conflict = (
            await db.execute(
                select(models.Member.id).where(
                    getattr(models.Member, field_name) == value,
                    models.Member.id != member.id,
                    models.Member.deleted_at.is_(None),
                )
            )
        ).first()
        if conflict:
            raise HTTPException(400, "该手机号或邮箱已被其他账号使用")
        setattr(member, field_name, value)

    await db.commit()
    return {"ok": True, "member": services.member_brief(member, await services.level_of(db, member))}


@router.post("/password")
async def change_password(
    payload: PasswordIn,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    if not verify_password(payload.old_password, member.password_hash):
        raise HTTPException(400, "原密码不正确")
    member.password_hash = hash_password(payload.new_password)
    member.token_version = int(member.token_version or 0) + 1
    services.add_log(db, member, request, action="password")
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    set_member_cookie(response, token, request)
    return {"ok": True}


@router.get("/level")
async def level_info(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    level = await services.level_of(db, member)
    levels = (
        await db.execute(
            select(models.MemberLevel)
            .where(models.MemberLevel.status == "active")
            .order_by(models.MemberLevel.sort, models.MemberLevel.min_points)
        )
    ).scalars().all()
    next_level = None
    for row in levels:
        if int(row.min_points or 0) > int(member.points or 0):
            next_level = row
            break
    return {
        "ok": True,
        "points": member.points,
        "level": services.member_brief(member, level)["level"],
        "next_level": (
            {"name": next_level.name, "min_points": next_level.min_points} if next_level else None
        ),
        "levels": [
            {
                "id": row.id,
                "name": row.name,
                "min_points": row.min_points,
                "discount_percent": row.discount_percent,
                "price_cents": row.price_cents,
                "benefits": row.benefits or [],
            }
            for row in levels
        ],
    }


# ---------------------------------------------------------------- 积分


@router.get("/points")
async def point_logs(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    rows = (
        await db.execute(
            select(models.MemberPointLog)
            .where(models.MemberPointLog.member_id == member.id)
            .order_by(models.MemberPointLog.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {
        "ok": True,
        "points": member.points,
        "checked_in": await services.has_checked_in_today(db, member.id),
        "items": [
            {
                "id": row.id,
                "change": row.change,
                "balance": row.balance,
                "kind": row.kind,
                "reason": row.reason,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@router.post("/checkin")
async def checkin(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    if await services.has_checked_in_today(db, member.id):
        raise HTTPException(400, "今天已经签到过了")
    balance = await services.award_points(
        db, member, services.CHECKIN_POINTS, kind="checkin", reason="每日签到"
    )
    await db.commit()
    return {"ok": True, "points": balance, "awarded": services.CHECKIN_POINTS}


# ---------------------------------------------------------------- 收货地址


def _address_dict(row: models.MemberAddress) -> dict[str, Any]:
    return {
        "id": row.id,
        "receiver": row.receiver,
        "phone": row.phone,
        "province": row.province,
        "city": row.city,
        "district": row.district,
        "detail": row.detail,
        "postcode": row.postcode,
        "is_default": row.is_default,
    }


async def _clear_default_address(db: AsyncSession, member_id: int) -> None:
    rows = (
        await db.execute(
            select(models.MemberAddress).where(
                models.MemberAddress.member_id == member_id,
                models.MemberAddress.is_default.is_(True),
            )
        )
    ).scalars().all()
    for row in rows:
        row.is_default = False


@router.get("/addresses")
async def list_addresses(request: Request, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    rows = (
        await db.execute(
            select(models.MemberAddress)
            .where(models.MemberAddress.member_id == member.id)
            .order_by(models.MemberAddress.is_default.desc(), models.MemberAddress.id.desc())
        )
    ).scalars().all()
    return {"ok": True, "items": [_address_dict(row) for row in rows]}


@router.post("/addresses")
async def create_address(
    payload: AddressIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    if payload.is_default:
        await _clear_default_address(db, member.id)
    row = models.MemberAddress(
        site_id=member.site_id,
        member_id=member.id,
        receiver=payload.receiver.strip()[:60],
        phone=payload.phone.strip()[:30],
        province=_clean(payload.province, 60),
        city=_clean(payload.city, 60),
        district=_clean(payload.district, 60),
        detail=payload.detail.strip()[:300],
        postcode=_clean(payload.postcode, 20),
        is_default=payload.is_default,
    )
    db.add(row)
    await db.commit()
    return {"ok": True, "id": row.id}


@router.patch("/addresses/{address_id}")
async def update_address(
    address_id: int,
    payload: AddressIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    row = await db.get(models.MemberAddress, address_id)
    if row is None or row.member_id != member.id:
        raise HTTPException(404, "地址不存在")
    if payload.is_default:
        await _clear_default_address(db, member.id)
    row.receiver = payload.receiver.strip()[:60]
    row.phone = payload.phone.strip()[:30]
    row.province = _clean(payload.province, 60)
    row.city = _clean(payload.city, 60)
    row.district = _clean(payload.district, 60)
    row.detail = payload.detail.strip()[:300]
    row.postcode = _clean(payload.postcode, 20)
    row.is_default = payload.is_default
    await db.commit()
    return {"ok": True}


@router.post("/addresses/{address_id}/default")
async def set_default_address(
    address_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    row = await db.get(models.MemberAddress, address_id)
    if row is None or row.member_id != member.id:
        raise HTTPException(404, "地址不存在")
    await _clear_default_address(db, member.id)
    row.is_default = True
    await db.commit()
    return {"ok": True}


@router.delete("/addresses/{address_id}")
async def delete_address(
    address_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    row = await db.get(models.MemberAddress, address_id)
    if row is None or row.member_id != member.id:
        raise HTTPException(404, "地址不存在")
    await db.delete(row)
    await db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- 收藏


@router.get("/favorites")
async def list_favorites(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    rows = (
        await db.execute(
            select(models.MemberFavorite)
            .where(models.MemberFavorite.member_id == member.id)
            .order_by(models.MemberFavorite.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {
        "ok": True,
        "items": [
            {
                "id": row.id,
                "entry_id": row.entry_id,
                "kind": row.kind,
                "title": row.title,
                "url": row.url,
                "cover": row.cover,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@router.post("/favorites")
async def add_favorite(
    payload: FavoriteIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    url = payload.url.strip()[:500]
    if not url:
        raise HTTPException(400, "收藏地址不能为空")
    existing = (
        await db.execute(
            select(models.MemberFavorite).where(
                models.MemberFavorite.member_id == member.id,
                models.MemberFavorite.url == url,
            )
        )
    ).scalars().first()
    if existing is not None:
        return {"ok": True, "id": existing.id, "duplicated": True}
    row = models.MemberFavorite(
        site_id=member.site_id,
        member_id=member.id,
        entry_id=payload.entry_id,
        kind=(payload.kind or "article")[:30],
        title=payload.title.strip()[:200] or url[:200],
        url=url,
        cover=_clean(payload.cover, 500),
    )
    db.add(row)
    await db.commit()
    return {"ok": True, "id": row.id}


@router.delete("/favorites/{favorite_id}")
async def delete_favorite(
    favorite_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    row = await db.get(models.MemberFavorite, favorite_id)
    if row is None or row.member_id != member.id:
        raise HTTPException(404, "收藏不存在")
    await db.delete(row)
    await db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- 消息


@router.get("/messages")
async def list_messages(
    request: Request,
    only_unread: bool = False,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    conds = [
        or_(
            models.MemberMessage.member_id == member.id,
            models.MemberMessage.member_id.is_(None),
        )
    ]
    if only_unread:
        conds.append(models.MemberMessage.is_read.is_(False))
    rows = (
        await db.execute(
            select(models.MemberMessage)
            .where(*conds)
            .order_by(models.MemberMessage.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    unread = (
        await db.execute(
            select(func.count()).select_from(models.MemberMessage).where(
                or_(
                    models.MemberMessage.member_id == member.id,
                    models.MemberMessage.member_id.is_(None),
                ),
                models.MemberMessage.is_read.is_(False),
            )
        )
    ).scalar_one()
    return {
        "ok": True,
        "unread": int(unread or 0),
        "items": [
            {
                "id": row.id,
                "category": row.category,
                "title": row.title,
                "body": row.body,
                "link": row.link,
                "is_read": row.is_read,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@router.post("/messages/read-all")
async def read_all_messages(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    # 只把「发给本人」的标记已读；广播消息不落每人的已读状态（无会员-消息关联表）。
    rows = (
        await db.execute(
            select(models.MemberMessage).where(
                models.MemberMessage.member_id == member.id,
                models.MemberMessage.is_read.is_(False),
            )
        )
    ).scalars().all()
    now = datetime.now(services.UTC)
    for row in rows:
        row.is_read = True
        row.read_at = now
    await db.commit()
    return {"ok": True}


@router.get("/login-logs")
async def login_logs(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await services.get_current_member(request, db)
    rows = (
        await db.execute(
            select(models.MemberLoginLog)
            .where(models.MemberLoginLog.member_id == member.id)
            .order_by(models.MemberLoginLog.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {
        "ok": True,
        "items": [
            {
                "id": row.id,
                "ip": row.ip,
                "user_agent": row.user_agent,
                "action": row.action,
                "status": row.status,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }
