"""会员中心页面表单动作（POST + 303）。

放在 ``/api/v1/member/page`` 下，是因为站点 nginx 对「未命中的 GET 路径」
只转发到 ``/api/v1/page``；POST 走 /api 前缀最稳，不依赖转发规则。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms.models import ContentType, Entry
from cenkor_admin.apps.member import models, services
from cenkor_admin.apps.member.security import (
    clear_member_cookie,
    create_member_token,
    set_member_cookie,
)
from cenkor_admin.core.db import get_db
from cenkor_admin.core.security import hash_password, verify_password

router = APIRouter()


def _back(tab: str, *, msg: str | None = None, error: str | None = None) -> RedirectResponse:
    params: dict[str, str] = {"tab": tab}
    if msg:
        params["msg"] = msg
    if error:
        params["error"] = error
    return RedirectResponse(f"/account?{urlencode(params)}", status_code=303)


def _login_back(error: str, next_url: str = "/account") -> RedirectResponse:
    return RedirectResponse(
        f"/login?{urlencode({'error': error, 'next': next_url})}", status_code=303
    )


def _text(form: Any, key: str, default: str = "") -> str:
    value = form.get(key)
    return str(value).strip() if value is not None else default


def _safe_next(value: str) -> str:
    value = (value or "").strip()
    return value if value.startswith("/") and not value.startswith("//") else "/account"


async def _member_or_redirect(
    request: Request, db: AsyncSession
) -> tuple[models.Member | None, RedirectResponse | None]:
    member = await services.load_member_from_request(request, db)
    if member is None:
        return None, _login_back("请先登录")
    return member, None


@router.post("/login")
async def do_login(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    form = await request.form()
    identifier = _text(form, "identifier")
    password = _text(form, "password")
    next_url = _safe_next(_text(form, "next", "/account"))
    member = await services.find_member_by_identifier(db, identifier)
    if member is None or not verify_password(password, member.password_hash):
        return _login_back("账号或密码不正确", next_url)
    if member.status != "active":
        return _login_back("账号已被停用，请联系管理员", next_url)
    member.last_login_at = datetime.now(services.UTC)
    member.last_login_ip = services.client_ip(request)
    services.add_log(db, member, request, action="login")
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    response = RedirectResponse(next_url, status_code=303)
    set_member_cookie(response, token, request)
    return response


@router.post("/register")
async def do_register(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    form = await request.form()
    password = _text(form, "password")
    if password != _text(form, "password2"):
        return RedirectResponse(
            f"/register?{urlencode({'error': '两次输入的密码不一致'})}", status_code=303
        )
    try:
        member = await services.create_member(
            db,
            request,
            username=_text(form, "username"),
            password=password,
            phone=_text(form, "phone"),
            email=_text(form, "email"),
            nickname=_text(form, "nickname"),
        )
    except ValueError as exc:
        return RedirectResponse(
            f"/register?{urlencode({'error': str(exc)})}", status_code=303
        )
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    response = RedirectResponse(_safe_next(_text(form, "next", "/account")), status_code=303)
    set_member_cookie(response, token, request)
    return response


@router.post("/logout")
async def do_logout() -> RedirectResponse:
    response = RedirectResponse("/", status_code=303)
    clear_member_cookie(response)
    return response


@router.post("/profile")
async def save_profile(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    form = await request.form()

    nickname = _text(form, "nickname")[:80]
    if nickname:
        member.nickname = nickname
    gender = _text(form, "gender")
    if gender in {"unknown", "male", "female"}:
        member.gender = gender
    birthday = _text(form, "birthday")
    if birthday:
        try:
            member.birthday = date.fromisoformat(birthday)
        except ValueError:
            return _back("profile", error="生日格式应形如 2020-01-01")
    else:
        member.birthday = None
    member.avatar = _text(form, "avatar")[:500] or None
    member.bio = _text(form, "bio")[:500] or None

    for field_name, limit in (("phone", 30), ("email", 160)):
        value = _text(form, field_name)[:limit] or None
        if value and value != getattr(member, field_name):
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
                return _back("profile", error="该手机号或邮箱已被其他账号使用")
        setattr(member, field_name, value)

    services.add_log(db, member, request, action="profile")
    await db.commit()
    return _back("profile", msg="资料已保存")


@router.post("/password")
async def save_password(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    form = await request.form()
    old_password = _text(form, "old_password")
    new_password = _text(form, "new_password")
    if not verify_password(old_password, member.password_hash):
        return _back("security", error="原密码不正确")
    if len(new_password) < 6:
        return _back("security", error="新密码至少 6 位")
    if new_password != _text(form, "new_password2"):
        return _back("security", error="两次输入的新密码不一致")
    member.password_hash = hash_password(new_password)
    member.token_version = int(member.token_version or 0) + 1
    services.add_log(db, member, request, action="password")
    token = create_member_token(member.id, member.site_id, token_version=member.token_version)
    await db.commit()
    response = _back("security", msg="密码已更新")
    set_member_cookie(response, token, request)
    return response


@router.post("/checkin")
async def do_checkin(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    if await services.has_checked_in_today(db, member.id):
        return _back("points", error="今天已经签到过了")
    balance = await services.award_points(
        db, member, services.CHECKIN_POINTS, kind="checkin", reason="每日签到"
    )
    await db.commit()
    return _back("points", msg=f"签到成功，获得 {services.CHECKIN_POINTS} 积分（当前 {balance}）")


@router.post("/address/add")
async def add_address(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    form = await request.form()
    receiver = _text(form, "receiver")[:60]
    phone = _text(form, "phone")[:30]
    detail = _text(form, "detail")[:300]
    if not receiver or not phone or not detail:
        return _back("address", error="收货人、手机号和详细地址不能为空")
    is_default = bool(form.get("is_default"))
    if is_default:
        rows = (
            await db.execute(
                select(models.MemberAddress).where(
                    models.MemberAddress.member_id == member.id,
                    models.MemberAddress.is_default.is_(True),
                )
            )
        ).scalars().all()
        for row in rows:
            row.is_default = False
    db.add(
        models.MemberAddress(
            site_id=member.site_id,
            member_id=member.id,
            receiver=receiver,
            phone=phone,
            province=_text(form, "province")[:60] or None,
            city=_text(form, "city")[:60] or None,
            district=_text(form, "district")[:60] or None,
            detail=detail,
            is_default=is_default,
        )
    )
    await db.commit()
    return _back("address", msg="地址已保存")


async def _load_address(
    db: AsyncSession, member: models.Member, address_id: int
) -> models.MemberAddress | None:
    row = await db.get(models.MemberAddress, address_id)
    if row is None or row.member_id != member.id:
        return None
    return row


@router.post("/address/{address_id}/delete")
async def delete_address(
    address_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    row = await _load_address(db, member, address_id)
    if row is None:
        return _back("address", error="地址不存在")
    await db.delete(row)
    await db.commit()
    return _back("address", msg="地址已删除")


@router.post("/address/{address_id}/default")
async def default_address(
    address_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    row = await _load_address(db, member, address_id)
    if row is None:
        return _back("address", error="地址不存在")
    rows = (
        await db.execute(
            select(models.MemberAddress).where(
                models.MemberAddress.member_id == member.id,
                models.MemberAddress.is_default.is_(True),
            )
        )
    ).scalars().all()
    for other in rows:
        other.is_default = False
    row.is_default = True
    await db.commit()
    return _back("address", msg="已设为默认地址")


@router.post("/favorite/add")
async def add_favorite(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    form = await request.form()
    url = _text(form, "url")[:500]
    title = _text(form, "title")[:200]
    if not url:
        return _back("favorite", error="收藏链接不能为空")
    existing = (
        await db.execute(
            select(models.MemberFavorite).where(
                models.MemberFavorite.member_id == member.id,
                models.MemberFavorite.url == url,
            )
        )
    ).scalars().first()
    if existing is not None:
        return _back("favorite", error="这个地址已经收藏过了")
    db.add(
        models.MemberFavorite(
            site_id=member.site_id,
            member_id=member.id,
            entry_id=int(form["entry_id"]) if str(form.get("entry_id") or "").isdigit() else None,
            kind=_text(form, "kind", "article")[:30] or "article",
            title=title or url[:200],
            url=url,
        )
    )
    await db.commit()
    return _back("favorite", msg="已加入收藏")


@router.post("/favorite/{favorite_id}/delete")
async def delete_favorite(
    favorite_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    row = await db.get(models.MemberFavorite, favorite_id)
    if row is None or row.member_id != member.id:
        return _back("favorite", error="收藏不存在")
    await db.delete(row)
    await db.commit()
    return _back("favorite", msg="已移除收藏")


@router.post("/messages/read-all")
async def read_all(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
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
    return _back("message", msg="已全部标为已读")


@router.post("/messages/{message_id}/read")
async def read_one(
    message_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    row = await db.get(models.MemberMessage, message_id)
    if row is None or row.member_id != member.id:
        return _back("message", error="消息不存在")
    row.is_read = True
    row.read_at = datetime.now(services.UTC)
    await db.commit()
    return _back("message")


async def _feature_on(db: AsyncSession, member: models.Member, key: str) -> bool:
    from cenkor_admin.apps.cms.feature_flags import get_features

    try:
        return bool((await get_features(db, member.site_id or 1)).get(key))
    except ValueError:
        return False


@router.post("/post-create")
async def create_post(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    if not await _feature_on(db, member, "member_post"):
        return _back("posts", error="本站未开启会员投稿")
    form = await request.form()
    title = _text(form, "title")[:200]
    body = _text(form, "body")[:20000]
    if not title or not body:
        return _back("posts", error="标题和正文不能为空")
    ct = (
        await db.execute(
            select(ContentType).where(
                ContentType.key == "article", ContentType.deleted_at.is_(None)
            )
        )
    ).scalars().first()
    if ct is None:
        return _back("posts", error="站点缺少 article 内容类型，请联系管理员")
    db.add(
        Entry(
            content_type_id=ct.id,
            slug=f"member-{uuid4().hex[:12]}",
            title=title,
            content={"text": body},
            custom_fields={},
            seo={},
            status="pending",
            origin="member",
            member_id=member.id,
        )
    )
    await db.commit()
    return _back("posts", msg="投稿已提交，等待审核")


@router.post("/post/{post_id}/delete")
async def delete_post(
    post_id: int, request: Request, db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    member, redirect = await _member_or_redirect(request, db)
    if redirect:
        return redirect
    assert member is not None
    entry = await db.get(Entry, post_id)
    if (
        entry is None
        or entry.deleted_at is not None
        or entry.member_id != member.id
        or entry.origin != "member"
    ):
        return _back("posts", error="投稿不存在")
    if entry.status not in {"draft", "pending", "rejected"}:
        return _back("posts", error="已进入发布流程的内容不能在这里删除")
    entry.deleted_at = datetime.now(services.UTC)
    await db.commit()
    return _back("posts", msg="投稿已删除")