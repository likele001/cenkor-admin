"""后台会员管理 API（需后台登录 + CMS 权限）。"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.member import models, services
from cenkor_admin.core.db import get_db

router = APIRouter()


class MemberPatchIn(BaseModel):
    status: str | None = None
    level_id: int | None = None
    remark: str | None = None
    nickname: str | None = None


class PointsIn(BaseModel):
    change: int
    reason: str | None = None


class BulkIn(BaseModel):
    ids: list[int]
    action: str = Field(description="enable / disable / delete")


class LevelIn(BaseModel):
    name: str
    slug: str
    sort: int = 0
    min_points: int = 0
    price_cents: int = 0
    discount_percent: int = 100
    benefits: list[str] | None = None
    is_default: bool = False
    status: str = "active"


class MessageIn(BaseModel):
    title: str
    body: str | None = None
    category: str = "system"
    link: str | None = None


@router.get("/members")
async def list_members(
    keyword: str | None = None,
    status: str | None = None,
    level_id: int | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    conds = [models.Member.deleted_at.is_(None)]
    if keyword:
        like = f"%{keyword.strip()}%"
        conds.append(
            or_(
                models.Member.username.ilike(like),
                models.Member.nickname.ilike(like),
                models.Member.phone.ilike(like),
                models.Member.email.ilike(like),
            )
        )
    if status:
        conds.append(models.Member.status == status)
    if level_id:
        conds.append(models.Member.level_id == level_id)

    total = (
        await db.execute(select(func.count()).select_from(models.Member).where(*conds))
    ).scalar_one()
    rows = (
        await db.execute(
            select(models.Member)
            .where(*conds)
            .order_by(models.Member.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    level_ids = {row.level_id for row in rows if row.level_id}
    levels = {}
    if level_ids:
        level_rows = (
            await db.execute(
                select(models.MemberLevel).where(models.MemberLevel.id.in_(level_ids))
            )
        ).scalars().all()
        levels = {row.id: row for row in level_rows}
    return {
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
        "items": [
            {
                **services.member_brief(row, levels.get(row.level_id or 0)),
                "remark": row.remark,
                "last_login_ip": row.last_login_ip,
            }
            for row in rows
        ],
    }


@router.get("/members/{member_id}")
async def member_detail(member_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    member = await db.get(models.Member, member_id)
    if member is None or member.deleted_at is not None:
        raise HTTPException(404, "会员不存在")
    points = (
        await db.execute(
            select(models.MemberPointLog)
            .where(models.MemberPointLog.member_id == member.id)
            .order_by(models.MemberPointLog.id.desc())
            .limit(30)
        )
    ).scalars().all()
    logs = (
        await db.execute(
            select(models.MemberLoginLog)
            .where(models.MemberLoginLog.member_id == member.id)
            .order_by(models.MemberLoginLog.id.desc())
            .limit(20)
        )
    ).scalars().all()
    favorites = (
        await db.execute(
            select(func.count())
            .select_from(models.MemberFavorite)
            .where(models.MemberFavorite.member_id == member.id)
        )
    ).scalar_one()
    return {
        "member": {
            **services.member_brief(member, await services.level_of(db, member)),
            "remark": member.remark,
            "last_login_ip": member.last_login_ip,
            "registered_ip": member.registered_ip,
            "token_version": member.token_version,
        },
        "points_logs": [
            {
                "id": row.id,
                "change": row.change,
                "balance": row.balance,
                "kind": row.kind,
                "reason": row.reason,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in points
        ],
        "login_logs": [
            {
                "id": row.id,
                "ip": row.ip,
                "user_agent": row.user_agent,
                "action": row.action,
                "status": row.status,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in logs
        ],
        "favorites": int(favorites or 0),
    }


@router.patch("/members/{member_id}")
async def patch_member(
    member_id: int, payload: MemberPatchIn, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await db.get(models.Member, member_id)
    if member is None or member.deleted_at is not None:
        raise HTTPException(404, "会员不存在")
    if payload.status is not None:
        if payload.status not in {"active", "disabled", "pending"}:
            raise HTTPException(400, "状态只能是 active / disabled / pending")
        member.status = payload.status
        if payload.status != "active":
            member.token_version = int(member.token_version or 0) + 1
    if payload.level_id is not None:
        level = await db.get(models.MemberLevel, payload.level_id)
        if level is None:
            raise HTTPException(400, "等级不存在")
        member.level_id = level.id
    if payload.remark is not None:
        member.remark = payload.remark.strip()[:2000]
    if payload.nickname is not None:
        member.nickname = payload.nickname.strip()[:80]
    await db.commit()
    return {"ok": True}


@router.post("/members/{member_id}/points")
async def adjust_points(
    member_id: int, payload: PointsIn, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await db.get(models.Member, member_id)
    if member is None or member.deleted_at is not None:
        raise HTTPException(404, "会员不存在")
    if payload.change == 0:
        raise HTTPException(400, "调整值不能为 0")
    balance = await services.award_points(
        db, member, payload.change, kind="admin", reason=payload.reason or "后台调整"
    )
    await db.commit()
    return {"ok": True, "points": balance}


@router.post("/members/{member_id}/message")
async def send_message(
    member_id: int, payload: MessageIn, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await db.get(models.Member, member_id)
    if member is None or member.deleted_at is not None:
        raise HTTPException(404, "会员不存在")
    db.add(
        models.MemberMessage(
            site_id=member.site_id,
            member_id=member.id,
            category=payload.category[:30],
            title=payload.title.strip()[:200],
            body=payload.body,
            link=payload.link,
        )
    )
    await db.commit()
    return {"ok": True}


@router.post("/members/bulk")
async def bulk_action(payload: BulkIn, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    if not payload.ids:
        raise HTTPException(400, "请选择会员")
    rows = (
        await db.execute(
            select(models.Member).where(
                models.Member.id.in_(payload.ids), models.Member.deleted_at.is_(None)
            )
        )
    ).scalars().all()
    changed = 0
    for row in rows:
        if payload.action == "disable":
            row.status = "disabled"
            row.token_version = int(row.token_version or 0) + 1
        elif payload.action == "enable":
            row.status = "active"
        elif payload.action == "delete":
            row.deleted_at = datetime.now(UTC)
            row.status = "disabled"
            row.token_version = int(row.token_version or 0) + 1
        else:
            raise HTTPException(400, "不支持的批量操作")
        changed += 1
    await db.commit()
    return {"ok": True, "changed": changed}


@router.get("/levels")
async def list_levels(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(models.MemberLevel).order_by(
                models.MemberLevel.sort, models.MemberLevel.min_points
            )
        )
    ).scalars().all()
    counts = dict(
        (
            await db.execute(
                select(models.Member.level_id, func.count())
                .where(models.Member.deleted_at.is_(None))
                .group_by(models.Member.level_id)
            )
        ).all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "name": row.name,
                "slug": row.slug,
                "sort": row.sort,
                "min_points": row.min_points,
                "price_cents": row.price_cents,
                "discount_percent": row.discount_percent,
                "benefits": row.benefits or [],
                "is_default": row.is_default,
                "status": row.status,
                "members": int(counts.get(row.id, 0)),
            }
            for row in rows
        ]
    }


@router.post("/levels")
async def create_level(payload: LevelIn, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    exists = (
        await db.execute(
            select(models.MemberLevel.id).where(models.MemberLevel.slug == payload.slug)
        )
    ).first()
    if exists:
        raise HTTPException(400, "等级标识已存在")
    if payload.is_default:
        rows = (
            await db.execute(
                select(models.MemberLevel).where(models.MemberLevel.is_default.is_(True))
            )
        ).scalars().all()
        for row in rows:
            row.is_default = False
    row = models.MemberLevel(
        site_id=services.site_id_or_default(),
        name=payload.name.strip()[:60],
        slug=payload.slug.strip()[:60],
        sort=payload.sort,
        min_points=payload.min_points,
        price_cents=payload.price_cents,
        discount_percent=payload.discount_percent,
        benefits=payload.benefits,
        is_default=payload.is_default,
        status=payload.status,
    )
    db.add(row)
    await db.commit()
    return {"ok": True, "id": row.id}


@router.patch("/levels/{level_id}")
async def update_level(
    level_id: int, payload: LevelIn, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await db.get(models.MemberLevel, level_id)
    if row is None:
        raise HTTPException(404, "等级不存在")
    dup = (
        await db.execute(
            select(models.MemberLevel.id).where(
                models.MemberLevel.slug == payload.slug, models.MemberLevel.id != level_id
            )
        )
    ).first()
    if dup:
        raise HTTPException(400, "等级标识已存在")
    if payload.is_default:
        rows = (
            await db.execute(
                select(models.MemberLevel).where(models.MemberLevel.is_default.is_(True))
            )
        ).scalars().all()
        for other in rows:
            other.is_default = False
    row.name = payload.name.strip()[:60]
    row.slug = payload.slug.strip()[:60]
    row.sort = payload.sort
    row.min_points = payload.min_points
    row.price_cents = payload.price_cents
    row.discount_percent = payload.discount_percent
    row.benefits = payload.benefits
    row.is_default = payload.is_default
    row.status = payload.status
    await db.commit()
    return {"ok": True}


@router.delete("/levels/{level_id}")
async def delete_level(level_id: int, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    row = await db.get(models.MemberLevel, level_id)
    if row is None:
        raise HTTPException(404, "等级不存在")
    used = (
        await db.execute(
            select(func.count())
            .select_from(models.Member)
            .where(models.Member.level_id == level_id, models.Member.deleted_at.is_(None))
        )
    ).scalar_one()
    if used:
        raise HTTPException(400, "该等级下还有会员，无法删除")
    await db.delete(row)
    await db.commit()
    return {"ok": True}


@router.get("/stats")
async def stats(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    now = datetime.now(UTC)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = now - timedelta(days=7)

    total = (
        await db.execute(
            select(func.count())
            .select_from(models.Member)
            .where(models.Member.deleted_at.is_(None))
        )
    ).scalar_one()
    new_today = (
        await db.execute(
            select(func.count())
            .select_from(models.Member)
            .where(models.Member.deleted_at.is_(None), models.Member.created_at >= today)
        )
    ).scalar_one()
    active_week = (
        await db.execute(
            select(func.count())
            .select_from(models.Member)
            .where(models.Member.deleted_at.is_(None), models.Member.last_login_at >= week)
        )
    ).scalar_one()
    disabled = (
        await db.execute(
            select(func.count())
            .select_from(models.Member)
            .where(models.Member.deleted_at.is_(None), models.Member.status == "disabled")
        )
    ).scalar_one()
    return {
        "total": int(total or 0),
        "new_today": int(new_today or 0),
        "active_week": int(active_week or 0),
        "disabled": int(disabled or 0),
    }


@router.get("/export")
async def export_members(db: AsyncSession = Depends(get_db)) -> StreamingResponse:
    rows = (
        await db.execute(
            select(models.Member)
            .where(models.Member.deleted_at.is_(None))
            .order_by(models.Member.id.desc())
        )
    ).scalars().all()
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["ID", "用户名", "昵称", "手机号", "邮箱", "积分", "状态", "注册时间", "最后登录"])
    for row in rows:
        writer.writerow(
            [
                row.id,
                row.username,
                row.nickname or "",
                row.phone or "",
                row.email or "",
                row.points,
                row.status,
                row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else "",
                row.last_login_at.strftime("%Y-%m-%d %H:%M") if row.last_login_at else "",
            ]
        )
    buf.seek(0)
    filename = f"members-{datetime.now(UTC).strftime('%Y%m%d')}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
