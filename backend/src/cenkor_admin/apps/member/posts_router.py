"""会员投稿 API：会员在站点前台发布内容，进入待审核队列。

复用 ``cms_entries``（origin=member），后台沿用现有内容审核流。
身份走会员 Cookie，站点由 site_scope 自动隔离。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms.models import ContentType, Entry
from cenkor_admin.apps.member import services
from cenkor_admin.core.db import get_db

router = APIRouter()

# 只有这些状态允许会员继续编辑；已发布 / 已下架不可改
EDITABLE = {"draft", "pending", "rejected"}
MAX_TITLE = 200
MAX_BODY = 20000


class PostIn(BaseModel):
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    body: str = Field(min_length=1, max_length=MAX_BODY)
    category_id: int | None = None
    content_type_key: str = "article"


class PostPatchIn(BaseModel):
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    body: str | None = Field(default=None, max_length=MAX_BODY)
    category_id: int | None = None


async def _require_member(request: Request, db: AsyncSession):
    member = await services.load_member_from_request(request, db)
    if member is None:
        raise HTTPException(401, "请先登录会员")
    if (member.status or "active") != "active":
        raise HTTPException(403, "账号不可用")
    from cenkor_admin.apps.cms.feature_flags import get_features

    try:
        enabled = bool((await get_features(db, member.site_id or 1)).get("member_post"))
    except ValueError:
        enabled = False
    if not enabled:
        raise HTTPException(403, "本站未开启会员投稿")
    return member


async def _resolve_ct(db: AsyncSession, key: str) -> ContentType:
    ct = (
        await db.execute(
            select(ContentType).where(
                ContentType.key == key, ContentType.deleted_at.is_(None)
            )
        )
    ).scalars().first()
    if ct is None:
        raise HTTPException(400, f"内容类型不存在：{key}")
    return ct


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _brief(entry: Entry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "title": entry.title,
        "status": entry.status,
        "category_id": entry.category_id,
        "created_at": _iso(entry.created_at),
        "updated_at": _iso(entry.updated_at),
        "published_at": _iso(entry.published_at),
    }


@router.get("/posts")
async def list_my_posts(
    request: Request,
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await _require_member(request, db)
    conds = [
        Entry.member_id == member.id,
        Entry.origin == "member",
        Entry.deleted_at.is_(None),
    ]
    if status:
        conds.append(Entry.status == status)
    total = (
        await db.execute(select(func.count()).select_from(Entry).where(*conds))
    ).scalar_one()
    rows = (
        await db.execute(
            select(Entry)
            .where(*conds)
            .order_by(Entry.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()
    return {
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
        "items": [_brief(r) for r in rows],
    }


@router.post("/posts", status_code=201)
async def create_my_post(
    request: Request, payload: PostIn, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await _require_member(request, db)
    ct = await _resolve_ct(db, payload.content_type_key.strip() or "article")
    entry = Entry(
        content_type_id=ct.id,
        slug=f"member-{uuid4().hex[:12]}",
        title=payload.title.strip(),
        content={"text": payload.body},
        custom_fields={},
        seo={},
        category_id=payload.category_id,
        status="pending",
        origin="member",
        member_id=member.id,
    )
    db.add(entry)
    await db.commit()
    await db.refresh(entry)
    return {"ok": True, "post": _brief(entry)}


@router.get("/posts/{post_id}")
async def get_my_post(
    post_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await _require_member(request, db)
    entry = await db.get(Entry, post_id)
    if (
        entry is None
        or entry.deleted_at is not None
        or entry.member_id != member.id
        or entry.origin != "member"
    ):
        raise HTTPException(404, "投稿不存在")
    content = entry.content or {}
    return {
        "post": {
            **_brief(entry),
            "body": content.get("text") or content.get("content_md") or "",
        }
    }


@router.patch("/posts/{post_id}")
async def update_my_post(
    post_id: int,
    payload: PostPatchIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    member = await _require_member(request, db)
    entry = await db.get(Entry, post_id)
    if (
        entry is None
        or entry.deleted_at is not None
        or entry.member_id != member.id
        or entry.origin != "member"
    ):
        raise HTTPException(404, "投稿不存在")
    if entry.status not in EDITABLE:
        raise HTTPException(400, "当前状态不可编辑")
    if payload.title is not None:
        entry.title = payload.title.strip()
    if payload.body is not None:
        entry.content = {**(entry.content or {}), "text": payload.body}
    if payload.category_id is not None:
        entry.category_id = payload.category_id
    # 被驳回后再次提交，回到待审核
    if entry.status == "rejected":
        entry.status = "pending"
    await db.commit()
    await db.refresh(entry)
    return {"ok": True, "post": _brief(entry)}


@router.delete("/posts/{post_id}")
async def delete_my_post(
    post_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    member = await _require_member(request, db)
    entry = await db.get(Entry, post_id)
    if (
        entry is None
        or entry.deleted_at is not None
        or entry.member_id != member.id
        or entry.origin != "member"
    ):
        raise HTTPException(404, "投稿不存在")
    entry.deleted_at = datetime.now(UTC)
    await db.commit()
    return {"ok": True}
