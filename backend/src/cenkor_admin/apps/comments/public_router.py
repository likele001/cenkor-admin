"""Comments App · 公共路由（无需鉴权，M4·P3 4.2）

评论支持两种身份：
- 会员登录（cms_member Cookie）→ origin=member，记录 member_id
- 游客 → origin=guest，需填昵称
所有评论默认 pending，后台审核通过后公开可见。

评论功能受站点开关 ``features.comments`` 控制，默认关闭；关闭时列表与提交
都返回 403，前台模板也不会渲染评论区块。
"""

from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.comments.models import Comment
from cenkor_admin.apps.member import services as member_services
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()


async def _comments_enabled(db: AsyncSession) -> bool:
    """站点级评论开关。站点取不到时按关闭处理（与 feature_flags 默认值一致）。"""
    from cenkor_admin.apps.cms.feature_flags import get_features

    site_id = current_site_id() or 1
    try:
        return bool((await get_features(db, site_id)).get("comments"))
    except ValueError:
        return False


async def _require_enabled(db: AsyncSession) -> None:
    if not await _comments_enabled(db):
        raise HTTPException(403, "本站未开启评论功能")


async def _create_comment(
    db: AsyncSession, request: Request, body: dict[str, Any]
) -> Comment:
    """创建一条待审核评论。JSON 接口和原生表单接口共用这段逻辑。"""
    content_type_key = (body.get("content_type_key") or "").strip()
    object_id = body.get("object_id")
    content = (body.get("content") or "").strip()
    author_name = (body.get("author_name") or "").strip()
    if not content_type_key or object_id is None:
        raise HTTPException(400, "content_type_key 与 object_id 必填")
    try:
        object_id = int(object_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "object_id 必须是整数") from exc
    if not content:
        raise HTTPException(400, "评论内容不能为空")
    if len(content) > 2000:
        raise HTTPException(400, "评论过长（≤2000 字）")

    member = await member_services.load_member_from_request(request, db)
    if member is not None and (member.status or "active") == "active":
        origin = "member"
        member_id = member.id
        author_name = (member.nickname or member.username or author_name or "会员").strip()
    else:
        origin = "guest"
        member_id = None
        if not author_name:
            raise HTTPException(400, "请填写昵称")

    parent_id = body.get("parent_id")
    if parent_id not in (None, ""):
        try:
            parent_id = int(parent_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "父评论不合法") from exc
        parent = await db.get(Comment, parent_id)
        if not parent or parent.status != "approved":
            raise HTTPException(400, "父评论不存在或未通过审核")
    else:
        parent_id = None

    obj = Comment(
        site_id=current_site_id() or 1,
        content_type_key=content_type_key,
        object_id=object_id,
        parent_id=parent_id,
        author_name=author_name,
        author_email=body.get("author_email"),
        content=content,
        status="pending",
        origin=origin,
        member_id=member_id,
        ip=request.client.host if request.client else None,
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.get("/comments", response_model=dict[str, Any])
async def list_public_comments(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
    object_id: int = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """公开评论列表（仅已通过审核的）。站点隔离由 site_scope 自动处理。"""
    await _require_enabled(db)
    conds = [
        Comment.content_type_key == content_type_key,
        Comment.object_id == object_id,
        Comment.status == "approved",
    ]
    stmt = select(Comment).where(*conds).order_by(Comment.id.asc())
    total = len((await db.execute(select(Comment.id).where(*conds))).scalars().all())
    rows = (await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))).scalars().all()
    return {
        "items": [{
            "id": c.id, "parent_id": c.parent_id, "author_name": c.author_name,
            "member_id": c.member_id, "origin": c.origin,
            "content": c.content,
            "created_at": c.created_at.isoformat() if c.created_at else None,
        } for c in rows],
        "total": total, "page": page, "page_size": page_size,
    }


@router.post("/comments", response_model=dict[str, Any], status_code=201)
async def create_public_comment(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """发表评论（默认进入待审核）。会员登录后自动带会员身份。"""
    await _require_enabled(db)
    obj = await _create_comment(db, request, body)
    return {"id": obj.id, "status": obj.status, "origin": obj.origin, "message": "评论已提交，待审核"}


def _back_target(request: Request) -> str:
    """评论表单提交后的回跳地址：优先同源 Referer，否则回首页。"""
    referer = (request.headers.get("referer") or "").strip()
    if referer:
        parts = urlsplit(referer)
        same_host = not parts.netloc or parts.netloc == request.url.netloc
        if same_host and parts.path.startswith("/"):
            return f"{parts.path}?{parts.query}#comments" if parts.query else f"{parts.path}#comments"
    return "/#comments"


def _error_page(message: str, back: str) -> HTMLResponse:
    link = escape(back, quote=True)
    return HTMLResponse(
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>评论提交失败</title></head>"
        "<body style=\"font:15px/1.7 -apple-system,'PingFang SC',sans-serif;max-width:640px;"
        "margin:48px auto;padding:0 20px;color:#1f2937\">"
        "<h2 style=\"font-size:18px\">评论提交失败</h2>"
        f"<p style=\"color:#b91c1c\">{escape(message)}</p>"
        f"<p><a href=\"{link}\">返回上一页</a></p>"
        "</body></html>",
        status_code=400,
    )


@router.post("/comments/form")
async def create_public_comment_form(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """原生表单提交入口（无 JS 也能发评论）。

    主题里的评论表单直接 ``method="post"`` 到这里，提交成功后 303 回原页面。
    """
    await _require_enabled(db)
    form = await request.form()
    payload = {key: form.get(key) for key in (
        "content_type_key", "object_id", "parent_id", "content", "author_name", "author_email",
    )}
    try:
        await _create_comment(db, request, payload)
    except HTTPException as exc:
        return _error_page(str(exc.detail), _back_target(request))
    return RedirectResponse(_back_target(request), status_code=303)
