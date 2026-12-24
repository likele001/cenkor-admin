"""CMS 内容引擎路由（Content Types / Field Groups / Field Definitions / Field Options / Categories / Tags / Entries）"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from cenkor_admin.api.deps import get_current_user, require_permission
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import (
    models,
    permalink,
    schemas,
    state_machine,
    static_cache,
    url_resolver,
    version_diff,
)
from cenkor_admin.apps.cms.field_types import FIELD_TYPES, NEEDS_OPTIONS
from cenkor_admin.apps.cms.rbac_guard import cms_permission_guard
from cenkor_admin.core.db import get_db
from cenkor_admin.core.hooks import dispatch
from cenkor_admin.core.repository import apply_filters, paginate

# router 级挂细分权限守卫：一次覆盖全部内容引擎端点。
# 规则表见 apps/cms/rbac_guard.py；未命中规则的路径放行并告警。
router = APIRouter(dependencies=[Depends(cms_permission_guard)])
log = structlog.get_logger(__name__)


def _parse_dt(v: Any) -> datetime | None:
    """将 ISO 字符串/对象安全转为 tz-aware datetime（asyncpg timestamptz 拒绝裸字符串）。"""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, str):
        try:
            # Python 3.11+ fromisoformat 支持 'Z'
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    return None


async def _snapshot_version(
    db: AsyncSession,
    entry: models.Entry,
    user_id: int | None,
    note: str | None = None,
) -> models.EntryVersion:
    """为 Entry 生成下一条版本快照（不可变，M1·P0 版本控制）。"""
    last = (await db.execute(
        select(func.max(models.EntryVersion.version))
        .where(models.EntryVersion.entry_id == entry.id)
    )).scalar()
    next_version = (last or 0) + 1
    snap = models.EntryVersion(
        entry_id=entry.id,
        version=next_version,
        data={
            "slug": entry.slug,
            "title": entry.title,
            "content": entry.content or {},
            "custom_fields": entry.custom_fields or {},
            "seo": entry.seo or {},
            "category_id": entry.category_id,
            "status": entry.status,
            "published_at": entry.published_at.isoformat() if entry.published_at else None,
            "scheduled_at": entry.scheduled_at.isoformat() if entry.scheduled_at else None,
            "expire_at": entry.expire_at.isoformat() if entry.expire_at else None,
            "sort": entry.sort,
        },
        created_by=user_id,
        note=note,
    )
    db.add(snap)
    await db.commit()
    await db.refresh(snap)
    return snap


async def _purge_static(db: AsyncSession, site_id: int | None, slugs: Any) -> None:
    """[P2] 条目变更后清掉已落盘的静态详情页。

    一律在 **commit 之后** 调：先删文件后提交，一旦事务回滚就会留下「文件没了但
    数据库没变」的空洞（虽然下次访问会自动重建，但中间必然多一次回源）；
    反过来最多多渲染一次，结果始终正确。
    缓存失效失败只记日志，永不影响主流程。
    """
    if not static_cache.cache_enabled() or not site_id:
        return
    if isinstance(slugs, str):
        slugs = [slugs]
    targets = {s for s in (slugs or []) if isinstance(s, str) and s}
    if not targets:
        return
    try:
        for slug in targets:
            await static_cache.purge_entry_by_site(db, site_id, slug)
    except Exception as exc:
        log.warning("static_cache.purge_failed", slugs=sorted(targets), error=str(exc))


async def _purge_site_static(db: AsyncSession, site_id: int | None) -> None:
    """[P2] 清掉整站静态页。

    分类/标签改名会出现在该分类下**所有**条目的详情页（面包屑、分类 chip），
    精确算出受影响的 slug 得把条目表拉一遍，不如整站撤掉让下次访问重建。
    这是低频操作，代价只是几十个页面重渲染一次。
    """
    if not static_cache.cache_enabled() or not site_id:
        return
    try:
        await static_cache.purge_site_by_id(db, site_id)
    except Exception as exc:
        log.warning("static_cache.purge_site_failed", site_id=site_id, error=str(exc))


# ============================================================
# URL 规则写入辅助
# ============================================================

def _validate_url_pattern(raw: Any, kind: str) -> str | None:
    """校验一条 URL 规则模板，返回规范化结果。

    空值 = 「不覆盖」，返回 None；非法规则抛 400，把原因直接给用户看。
    非法规则绝不能静默存进去 —— 那样页面上看着配好了，前台却用旧规则渲染，
    排查起来非常费时间。
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(400, "URL 规则必须是字符串")
    text = raw.strip()
    if not text:
        return None
    try:
        return permalink.validate_pattern(text, kind)
    except permalink.RuleError as exc:
        raise HTTPException(400, f"URL 规则不合法：{exc}") from exc


def _validate_url_template_file(raw: Any) -> str | None:
    """校验栏目模板文件名：只允许主题内安全路径，防路径穿越。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(400, "模板文件名必须是字符串")
    text = raw.strip()
    if not text:
        return None
    if text.startswith("/") or ".." in text or "\\" in text or len(text) > 120:
        raise HTTPException(400, "模板文件名不合法（只能填主题内的相对路径，如 list.html）")
    return text


def _validate_user_path(raw: Any, site_id: int | None) -> str | None:
    """校验用户手填的固定路径（``cms_entries.url_path``）。

    手填路径会**完全绕开**规则引擎，优先级最高，所以必须比规则更严：
    只允许站内相对路径，禁止 ``..``、禁止协议头、禁止空段。
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(400, "自定义路径必须是字符串")
    text = raw.strip()
    if not text:
        return None
    # 协议头检查必须针对**原始输入**，不能针对规范化后的路径。
    #
    # normalize_user_path 会把连续斜杠压成一个，于是 `https://evil.com/x`
    # 变成 `/https:/evil.com/x` —— 里面的 `://` 已经没了，
    # 后面再查 `://` 永远查不到，外部地址就被当成站内路径存进了库。
    if "://" in text:
        raise HTTPException(400, "自定义路径只能是站内相对路径")
    # 协议相对 URL（//host/path）：浏览器会当成外站地址跳走，必须拒。
    # 但 `//mes//abc.html` 是历史支持的冗余斜杠写法，不能一刀切 ——
    # 只在首段长得像主机名（含点或端口）时才判定为协议相对 URL。
    if text.startswith("//"):
        host = text[2:].split("/", 1)[0]
        if "." in host or ":" in host:
            raise HTTPException(400, "自定义路径只能是站内相对路径")
    if "\\" in text:
        raise HTTPException(400, "自定义路径不能包含反斜杠")
    path = url_resolver.normalize_user_path(text)
    if path == "/":
        raise HTTPException(400, "自定义路径不能是根路径")
    if ".." in path.split("/"):
        raise HTTPException(400, "自定义路径不能包含 ..")
    if len(path) > 300:
        raise HTTPException(400, "自定义路径太长了（上限 300 字符）")
    return path


async def _assert_url_path_free(
    db: AsyncSession, site_id: int | None, path: str, exclude_id: int | None = None
) -> None:
    """手填路径在同一站点内必须唯一（唯一索引兜底，这里先给出人话报错）。"""
    stmt = select(models.Entry.id).where(
        models.Entry.url_path == path,
        models.Entry.deleted_at.is_(None),
    )
    if site_id is not None:
        stmt = stmt.where(models.Entry.site_id == site_id)
    if exclude_id is not None:
        stmt = stmt.where(models.Entry.id != exclude_id)
    hit = (await db.execute(stmt)).first()
    if hit is not None:
        raise HTTPException(409, f"自定义路径 `{path}` 已被其他内容占用")


# ============================================================
# Content Types
# ============================================================

@router.get("/content-types", response_model=dict[str, Any])
async def list_content_types(
    db: AsyncSession = Depends(get_db),
    search: str | None = Query(None),
    include_deleted: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    conds = apply_filters(
        models.ContentType,
        search=search,
        search_fields=["key", "name"],
        include_deleted=include_deleted,
    )
    stmt = (
        select(models.ContentType)
        .where(*conds)
        .options(
            selectinload(models.ContentType.field_groups),
            selectinload(models.ContentType.field_definitions)
            .selectinload(models.FieldDefinition.field_options),
        )
        .order_by(models.ContentType.id)
    )
    data = await paginate(db, stmt, page=page, page_size=page_size)
    return {
        "items": [schemas.ContentTypeOut.model_validate(ct).model_dump() for ct in data["items"]],
        "total": data["total"],
        "page": data["page"],
        "page_size": data["page_size"],
    }


@router.post("/content-types", response_model=schemas.ContentTypeOut, status_code=status.HTTP_201_CREATED)
async def create_content_type(
    body: schemas.ContentTypeCreate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    existing = await db.execute(select(models.ContentType).where(models.ContentType.key == body.key))
    if existing.scalar_one_or_none():
        raise HTTPException(409, f"Content type key 已存在: {body.key}")
    obj = models.ContentType(**body.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    # 插件框架：触发 content_type 创建事件
    try:
        await dispatch("content_type.created", content_type=obj, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="content_type.created", error=str(e))
    return obj


@router.get("/content-types/{ct_id}", response_model=schemas.ContentTypeOut)
async def get_content_type(ct_id: int, db: AsyncSession = Depends(get_db)):
    stmt = (
        select(models.ContentType)
        .where(models.ContentType.id == ct_id, models.ContentType.deleted_at.is_(None))
        .options(
            selectinload(models.ContentType.field_groups),
            selectinload(models.ContentType.field_definitions)
            .selectinload(models.FieldDefinition.field_options),
        )
    )
    obj = (await db.execute(stmt)).unique().scalar_one_or_none()
    if not obj:
        raise HTTPException(404, "Content type not found")
    return obj


@router.patch("/content-types/{ct_id}", response_model=schemas.ContentTypeOut)
async def update_content_type(
    ct_id: int,
    body: schemas.ContentTypeUpdate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.ContentType, ct_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Content type not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.delete("/content-types/{ct_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_content_type(
    ct_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.ContentType, ct_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Content type not found")
    await db.execute(
        update(models.ContentType).where(models.ContentType.id == ct_id).values(deleted_at=func.now())
    )
    await db.commit()
    # 插件框架：触发 content_type 删除事件
    try:
        await dispatch("content_type.deleted", content_type_id=ct_id, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="content_type.deleted", error=str(e))


@router.post("/content-types/{ct_id}/restore", status_code=200)
async def restore_content_type(ct_id: int, db: AsyncSession = Depends(get_db)):
    await db.execute(
        update(models.ContentType).where(models.ContentType.id == ct_id).values(deleted_at=None)
    )
    await db.commit()
    return {"id": ct_id, "restored": True}


# ============================================================
# Field Groups
# ============================================================

@router.get("/content-types/{ct_id}/field-groups", response_model=list[schemas.FieldGroupOut])
async def list_field_groups(ct_id: int, db: AsyncSession = Depends(get_db)):
    ct = await db.get(models.ContentType, ct_id)
    if not ct or ct.deleted_at:
        raise HTTPException(404, "Content type not found")
    result = await db.execute(
        select(models.FieldGroup)
        .where(models.FieldGroup.content_type_id == ct_id)
        .order_by(models.FieldGroup.sort)
    )
    return result.scalars().all()


@router.post("/content-types/{ct_id}/field-groups", response_model=schemas.FieldGroupOut, status_code=status.HTTP_201_CREATED)
async def create_field_group(
    ct_id: int,
    body: schemas.FieldGroupCreate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    ct = await db.get(models.ContentType, ct_id)
    if not ct or ct.deleted_at:
        raise HTTPException(404, "Content type not found")
    existing = await db.execute(
        select(models.FieldGroup).where(
            models.FieldGroup.content_type_id == ct_id,
            models.FieldGroup.key == body.key,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(409, f"Field group key '{body.key}' 已存在")
    obj = models.FieldGroup(content_type_id=ct_id, **body.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.patch("/content-types/{ct_id}/field-groups/{gid}", response_model=schemas.FieldGroupOut)
async def update_field_group(
    ct_id: int,
    gid: int,
    body: schemas.FieldGroupUpdate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldGroup, gid)
    if not obj or obj.content_type_id != ct_id:
        raise HTTPException(404, "Field group not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.delete("/content-types/{ct_id}/field-groups/{gid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_field_group(
    ct_id: int, gid: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldGroup, gid)
    if not obj or obj.content_type_id != ct_id:
        raise HTTPException(404, "Field group not found")
    await db.delete(obj)
    await db.commit()


@router.post("/content-types/{ct_id}/field-groups/reorder", status_code=200)
async def reorder_field_groups(
    ct_id: int,
    body: schemas.ReorderRequest,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    for item in body.items:
        await db.execute(
            update(models.FieldGroup)
            .where(models.FieldGroup.id == item.id, models.FieldGroup.content_type_id == ct_id)
            .values(sort=item.sort)
        )
    await db.commit()
    return {"updated": len(body.items)}


# ============================================================
# Field Definitions
# ============================================================

@router.get("/content-types/{ct_id}/field-definitions", response_model=list[schemas.FieldDefinitionOut])
async def list_field_definitions(ct_id: int, db: AsyncSession = Depends(get_db)):
    ct = await db.get(models.ContentType, ct_id)
    if not ct or ct.deleted_at:
        raise HTTPException(404, "Content type not found")
    stmt = (
        select(models.FieldDefinition)
        .where(models.FieldDefinition.content_type_id == ct_id)
        .options(selectinload(models.FieldDefinition.field_options))
        .order_by(models.FieldDefinition.sort)
    )
    result = await db.execute(stmt)
    return result.unique().scalars().all()


@router.post("/content-types/{ct_id}/field-definitions", response_model=schemas.FieldDefinitionOut, status_code=status.HTTP_201_CREATED)
async def create_field_definition(
    ct_id: int,
    body: schemas.FieldDefinitionCreate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    ct = await db.get(models.ContentType, ct_id)
    if not ct or ct.deleted_at:
        raise HTTPException(404, "Content type not found")
    if body.field_type not in FIELD_TYPES:
        raise HTTPException(400, f"Invalid field_type: {body.field_type}")
    existing = await db.execute(
        select(models.FieldDefinition).where(
            models.FieldDefinition.content_type_id == ct_id,
            models.FieldDefinition.field_key == body.field_key,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(409, f"Field key '{body.field_key}' 已存在")
    if body.group_id:
        fg = await db.get(models.FieldGroup, body.group_id)
        if not fg or fg.content_type_id != ct_id:
            raise HTTPException(400, f"Field group {body.group_id} 不属于此内容类型")
    obj = models.FieldDefinition(
        content_type_id=ct_id,
        created_by=current.id,
        **body.model_dump(),
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.get("/field-definitions/{fd_id}", response_model=schemas.FieldDefinitionOut)
async def get_field_definition(fd_id: int, db: AsyncSession = Depends(get_db)):
    stmt = (
        select(models.FieldDefinition)
        .where(models.FieldDefinition.id == fd_id)
        .options(selectinload(models.FieldDefinition.field_options))
    )
    obj = (await db.execute(stmt)).unique().scalar_one_or_none()
    if not obj:
        raise HTTPException(404, "Field definition not found")
    return obj


@router.patch("/field-definitions/{fd_id}", response_model=schemas.FieldDefinitionOut)
async def update_field_definition(
    fd_id: int,
    body: schemas.FieldDefinitionUpdate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldDefinition, fd_id)
    if not obj:
        raise HTTPException(404, "Field definition not found")
    if body.field_type is not None and body.field_type not in FIELD_TYPES:
        raise HTTPException(400, f"Invalid field_type: {body.field_type}")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.delete("/field-definitions/{fd_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_field_definition(
    fd_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldDefinition, fd_id)
    if not obj:
        raise HTTPException(404, "Field definition not found")
    await db.delete(obj)
    await db.commit()


@router.post("/content-types/{ct_id}/field-definitions/reorder", status_code=200)
async def reorder_field_definitions(
    ct_id: int,
    body: schemas.ReorderRequest,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    for item in body.items:
        await db.execute(
            update(models.FieldDefinition)
            .where(models.FieldDefinition.id == item.id, models.FieldDefinition.content_type_id == ct_id)
            .values(sort=item.sort)
        )
    await db.commit()
    return {"updated": len(body.items)}


# ============================================================
# Field Options
# ============================================================

@router.get("/field-definitions/{fd_id}/options", response_model=list[schemas.FieldOptionOut])
async def list_field_options(fd_id: int, db: AsyncSession = Depends(get_db)):
    fd = await db.get(models.FieldDefinition, fd_id)
    if not fd:
        raise HTTPException(404, "Field definition not found")
    result = await db.execute(
        select(models.FieldOption)
        .where(models.FieldOption.definition_id == fd_id)
        .order_by(models.FieldOption.sort)
    )
    return result.scalars().all()


@router.post("/field-options", response_model=schemas.FieldOptionOut, status_code=status.HTTP_201_CREATED)
async def create_field_option(
    body: schemas.FieldOptionCreate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    fd = await db.get(models.FieldDefinition, body.definition_id)
    if not fd:
        raise HTTPException(404, "Field definition not found")
    if fd.field_type not in NEEDS_OPTIONS:
        raise HTTPException(400, f"Field type '{fd.field_type}' 不支持选项")
    obj = models.FieldOption(**body.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.patch("/field-options/{opt_id}", response_model=schemas.FieldOptionOut)
async def update_field_option(
    opt_id: int,
    body: schemas.FieldOptionUpdate,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldOption, opt_id)
    if not obj:
        raise HTTPException(404, "Field option not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.delete("/field-options/{opt_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_field_option(
    opt_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.FieldOption, opt_id)
    if not obj:
        raise HTTPException(404, "Field option not found")
    await db.delete(obj)
    await db.commit()


# ============================================================
# Categories
# ============================================================

@router.get("/categories", response_model=dict[str, Any])
async def list_categories(
    db: AsyncSession = Depends(get_db),
    content_type_key: str | None = Query(None),
    parent_id: int | None = Query(None),
    include_deleted: bool = Query(False),
):
    conds = []
    if content_type_key:
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )).scalar_one_or_none()
        if ct:
            conds.append(models.Category.content_type_id == ct.id)
    if parent_id is not None:
        conds.append(models.Category.parent_id == parent_id)
    if not include_deleted:
        conds.append(models.Category.deleted_at.is_(None))

    stmt = select(models.Category).where(*conds).order_by(models.Category.sort)
    result = await db.execute(stmt)
    items = result.scalars().all()
    return {"items": [_category_to_dict(c) for c in items]}


@router.get("/categories/tree", response_model=list[dict[str, Any]])
async def category_tree(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
):
    ct = (await db.execute(
        select(models.ContentType).where(models.ContentType.key == content_type_key)
    )).scalar_one_or_none()
    if not ct:
        raise HTTPException(404, f"Content type '{content_type_key}' not found")
    result = await db.execute(
        select(models.Category)
        .where(models.Category.content_type_id == ct.id, models.Category.deleted_at.is_(None))
        .order_by(models.Category.sort)
    )
    all_cats = result.scalars().all()
    tree = _build_category_tree(all_cats)
    return tree


@router.post("/categories", response_model=dict[str, Any], status_code=status.HTTP_201_CREATED)
async def create_category(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    ct_key = body.get("content_type_key") or body.get("content_type_id")
    if not ct_key:
        raise HTTPException(400, "content_type_key or content_type_id required")
    if isinstance(ct_key, str):
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == ct_key)
        )).scalar_one_or_none()
        if not ct:
            raise HTTPException(404, f"Content type '{ct_key}' not found")
        ct_id = ct.id
    else:
        ct_id = ct_key
    slug = body.get("slug")
    name = body.get("name")
    if not slug or not name:
        raise HTTPException(400, "slug and name required")
    # 栏目级 URL 规则：覆盖站点默认的栏目规则，只对这个栏目生效
    url_pattern = _validate_url_pattern(body.get("url_pattern"), "category")
    # 栏目级文章规则：该栏目下条目的详情页地址（与 url_pattern 正交），
    # 按 article 变量集校验；空 = 用站点默认 article 规则
    article_pattern = _validate_url_pattern(body.get("article_pattern"), "article")
    obj = models.Category(
        content_type_id=ct_id,
        parent_id=body.get("parent_id"),
        slug=slug,
        name=name,
        icon=body.get("icon"),
        color=body.get("color"),
        sort=body.get("sort", 0),
        url_pattern=url_pattern,
        article_pattern=article_pattern,
        template=_validate_url_template_file(body.get("template")),
        description=body.get("description"),
        seo=body.get("seo") or {},
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return _category_to_dict(obj)


@router.patch("/categories/{cat_id}", response_model=dict[str, Any])
async def update_category(
    cat_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Category, cat_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Category not found")
    for k in ("name", "slug", "icon", "color", "sort", "status", "parent_id",
              "description", "seo"):
        if k in body:
            setattr(obj, k, body[k])
    # 栏目 URL 规则：显式传 None / 空串 = 取消覆盖，回到站点默认
    if "url_pattern" in body:
        obj.url_pattern = _validate_url_pattern(body.get("url_pattern"), "category")
    # 栏目级文章规则：同上，只管该栏目下条目的详情页地址
    if "article_pattern" in body:
        obj.article_pattern = _validate_url_pattern(body.get("article_pattern"), "article")
    if "template" in body:
        obj.template = _validate_url_template_file(body.get("template"))
    await db.commit()
    await db.refresh(obj)
    # [P2] 分类名会出现在该分类下每条详情页的面包屑里，整站静态页撤掉重建
    await _purge_site_static(db, obj.site_id)
    # 规则改了，URL 生成和反解都要按新规则走 —— 清缓存
    url_resolver.invalidate(obj.site_id)
    return _category_to_dict(obj)


@router.delete("/categories/{cat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    cat_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Category, cat_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Category not found")
    child_count = (await db.execute(
        select(func.count()).select_from(models.Category)
        .where(models.Category.parent_id == cat_id, models.Category.deleted_at.is_(None))
    )).scalar()
    if child_count and child_count > 0:
        raise HTTPException(400, f"该分类下还有 {child_count} 个子分类，请先移动或删除")
    await db.execute(
        update(models.Category).where(models.Category.id == cat_id).values(deleted_at=func.now())
    )
    await db.commit()
    # [P2] 分类没了，详情页面包屑跟着变
    await _purge_site_static(db, obj.site_id)


@router.post("/categories/reorder", status_code=200)
async def reorder_categories(
    body: schemas.ReorderRequest,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    for item in body.items:
        await db.execute(
            update(models.Category).where(models.Category.id == item.id).values(sort=item.sort)
        )
    await db.commit()
    return {"updated": len(body.items)}


# ============================================================
# Tags
# ============================================================

@router.get("/tags", response_model=dict[str, Any])
async def list_tags(
    db: AsyncSession = Depends(get_db),
    content_type_key: str | None = Query(None),
    site_id: int | None = Query(None),
    search: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    # 标签管理需要跨站查看全量标签（默认不过滤 site_id），否则 site_scope
    # 会把列表锁死在当前 host 对应的单个站点，看起来「标签不完整」。
    from cenkor_admin.core.site_scope import site_scope_bypass

    conds = []
    if site_id:
        conds.append(models.Tag.site_id == site_id)
    if content_type_key:
        with site_scope_bypass():
            ct = (await db.execute(
                select(models.ContentType).where(models.ContentType.key == content_type_key)
            )).scalar_one_or_none()
        if ct:
            conds.append(models.Tag.content_type_id == ct.id)
    if search:
        conds.append(models.Tag.name.ilike(f"%{search}%"))
    stmt = select(models.Tag).where(*conds).order_by(models.Tag.name)
    with site_scope_bypass():
        data = await paginate(db, stmt, page=page, page_size=page_size)
    return {
        "items": [_tag_to_dict(t) for t in data["items"]],
        "total": data["total"],
        "page": data["page"],
        "page_size": data["page_size"],
    }


@router.post("/tags", response_model=dict[str, Any], status_code=status.HTTP_201_CREATED)
async def create_tag(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    ct_key = body.get("content_type_key") or body.get("content_type_id")
    if not ct_key:
        raise HTTPException(400, "content_type_key or content_type_id required")
    if isinstance(ct_key, str):
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == ct_key)
        )).scalar_one_or_none()
        if not ct:
            raise HTTPException(404, f"Content type '{ct_key}' not found")
        ct_id = ct.id
    else:
        ct_id = ct_key
    slug = body.get("slug")
    name = body.get("name")
    if not slug or not name:
        raise HTTPException(400, "slug and name required")
    existing = await db.execute(
        select(models.Tag).where(
            models.Tag.content_type_id == ct_id,
            models.Tag.slug == slug,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(409, f"Tag slug '{slug}' 已存在")
    obj = models.Tag(
        content_type_id=ct_id,
        slug=slug,
        name=name,
        color=body.get("color"),
        url_pattern=_validate_url_pattern(body.get("url_pattern"), "tag"),
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return _tag_to_dict(obj)


@router.patch("/tags/{tag_id}", response_model=dict[str, Any])
async def update_tag(
    tag_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Tag, tag_id)
    if not obj:
        raise HTTPException(404, "Tag not found")
    for k in ("name", "slug", "color"):
        if k in body:
            setattr(obj, k, body[k])
    # 标签 URL 规则：显式传 None / 空串 = 取消覆盖，回到站点默认
    if "url_pattern" in body:
        obj.url_pattern = _validate_url_pattern(body.get("url_pattern"), "tag")
    await db.commit()
    await db.refresh(obj)
    # [P2] 标签名也会渲染进详情页，整站静态页撤掉重建
    await _purge_site_static(db, obj.site_id)
    url_resolver.invalidate(obj.site_id)
    return _tag_to_dict(obj)


@router.delete("/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tag(
    tag_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Tag, tag_id)
    if not obj:
        raise HTTPException(404, "Tag not found")
    site_id = obj.site_id
    await db.delete(obj)
    await db.commit()
    await _purge_site_static(db, site_id)


# ============================================================
# Entries (通用内容)
# ============================================================

@router.get("/entries", response_model=dict[str, Any])
async def list_entries(
    db: AsyncSession = Depends(get_db),
    content_type_key: str | None = Query(None),
    category_id: int | None = Query(None),
    tag_id: int | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    search: str | None = Query(None),
    include_deleted: bool = Query(False),
    # 三态筛选：ai=只看 AI 产出；human=只看人工；具体值（draft/rewrite/translate）
    # =精确匹配某类 AI 来源。不传 = 全部。
    ai_origin: str | None = Query(None),
    origin: str | None = Query(None),
    is_top: bool | None = Query(None),
    is_recommended: bool | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    conds = apply_filters(
        models.Entry,
        search=search,
        search_fields=["title", "slug"],
        include_deleted=include_deleted,
    )
    if content_type_key:
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )).scalar_one_or_none()
        if ct:
            conds.append(models.Entry.content_type_id == ct.id)
    if category_id:
        conds.append(models.Entry.category_id == category_id)
    if status_filter:
        conds.append(models.Entry.status == status_filter)
    if tag_id:
        conds.append(models.Entry.id.in_(
            select(models.ContentTag.content_id).where(models.ContentTag.tag_id == tag_id)
        ))
    if ai_origin == "ai":
        conds.append(models.Entry.ai_origin.is_not(None))
    elif ai_origin == "human":
        conds.append(models.Entry.ai_origin.is_(None))
    elif ai_origin:
        conds.append(models.Entry.ai_origin == ai_origin)
    if origin:
        # 来源筛选：member=会员投稿，admin/空=后台录入
        conds.append(models.Entry.origin == origin)
    if is_top is not None:
        conds.append(models.Entry.is_top.is_(is_top))
    if is_recommended is not None:
        conds.append(models.Entry.is_recommended.is_(is_recommended))
    stmt = select(models.Entry).where(*conds).order_by(
        models.Entry.is_top.desc(), models.Entry.sort, models.Entry.id.desc()
    )
    data = await paginate(db, stmt, page=page, page_size=page_size)
    items = [_entry_to_dict(e) for e in data["items"]]

    # 列表里的 URL 要能直接点开前台详情页：按当前站点规则算一次规范地址。
    # 规则有缓存，栏目链一次性查全表，20 条不会产生明显开销。
    from cenkor_admin.core.site_scope import current_site_id
    sid = current_site_id() or 1
    site = await db.get(models.Site, sid)
    base = f"https://{site.domain}".rstrip("/") if site is not None and site.domain else ""
    if base:
        rules = await url_resolver.load_rules(db, sid)
        chains = await url_resolver.category_chains(db, sid)
        cat_rows = (await db.execute(
            select(models.Category.id, models.Category.slug).where(models.Category.site_id == sid)
        )).all()
        cat_slugs = {r.id: r.slug for r in cat_rows}
        ct_keys = {
            c.id: c.key
            for c in (await db.execute(select(models.ContentType))).scalars().all()
        }
        for e, d in zip(data["items"], items, strict=False):
            d["public_url"] = base + url_resolver.detail_url(
                rules,
                ct_keys.get(e.content_type_id, "article"),
                slug=e.slug,
                entry_id=e.id,
                catdir=chains.get(e.category_id),
                cat=cat_slugs.get(e.category_id),
                category_id=e.category_id,
                published=e.published_at,
                url_path=e.url_path,
            )
    return {
        "items": items,
        "total": data["total"],
        "page": data["page"],
        "page_size": data["page_size"],
    }


@router.post("/entries", response_model=dict[str, Any], status_code=status.HTTP_201_CREATED)
async def create_entry(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    ct_key = body.get("content_type_key") or body.get("content_type_id")
    if not ct_key:
        raise HTTPException(400, "content_type_key or content_type_id required")
    if isinstance(ct_key, str):
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == ct_key)
        )).scalar_one_or_none()
        if not ct:
            raise HTTPException(404, f"Content type '{ct_key}' not found")
        ct_id = ct.id
    else:
        ct_id = ct_key

    title = body.get("title")
    if not title:
        raise HTTPException(400, "title required")

    tag_ids = body.pop("tag_ids", [])

    body.pop("content_type_key", None)

    # 单条自定义路径：优先级最高，钉死之后规则再改也不动它
    url_path = _validate_user_path(body.get("url_path"), None)
    if url_path:
        await _assert_url_path_free(db, None, url_path)

    obj = models.Entry(
        content_type_id=ct_id,
        slug=body.get("slug"),
        title=title,
        content=body.get("content", {}),
        custom_fields=body.get("custom_fields", {}),
        seo=body.get("seo"),
        category_id=body.get("category_id"),
        status=body.get("status", "draft"),
        author_id=current.id,
        published_at=_parse_dt(body.get("published_at")),
        scheduled_at=_parse_dt(body.get("scheduled_at")),
        expire_at=_parse_dt(body.get("expire_at")),
        sort=body.get("sort", 0),
        is_top=bool(body.get("is_top", False)),
        is_recommended=bool(body.get("is_recommended", False)),
        url_path=url_path,
    )
    db.add(obj)
    await db.flush()

    for tid in tag_ids:
        db.add(models.ContentTag(
            content_type_id=ct_id,
            content_id=obj.id,
            tag_id=tid,
        ))

    await db.commit()
    await db.refresh(obj)
    # 插件框架：触发 entry 保存/创建事件（失败隔离）
    try:
        await dispatch("entry.created", entry=obj, db=db, user=current)
        await dispatch("entry.saved", entry=obj, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="entry.saved", error=str(e))
    # [P2C] 发布语义单独一个事件：entry.saved 是「存了一次」，下游 Agent 要的是「对外可见了」
    if obj.status == "published":
        try:
            await dispatch("entry.published", entry=obj, db=db, user=current)
        except Exception as e:
            log.warning("hook.dispatch_failed", hook="entry.published", error=str(e))
    # 版本控制：创建时生成 v1 快照
    try:
        await _snapshot_version(db, obj, current.id, note="创建")
    except Exception as e:
        log.warning("version.snapshot_failed", entry_id=obj.id, error=str(e))
    # [P2] 同名 slug 的旧静态页可能还躺在盘上（条目删过又新建），先清掉
    await _purge_static(db, obj.site_id, [obj.slug])
    return _entry_to_dict(obj)


@router.get("/entries/{entry_id}", response_model=dict[str, Any])
async def get_entry(entry_id: int, db: AsyncSession = Depends(get_db)):
    obj = await db.get(models.Entry, entry_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Entry not found")
    data = _entry_to_dict(obj)
    # 标签关联单独一张表，_entry_to_dict 里没有。缺了 tag_ids，编辑器打开时
    # 所有标签都是未勾选状态；用户再点一次保存，会用空数组把这批关联删掉。
    data["tag_ids"] = [
        int(tid)
        for tid in (
            await db.execute(
                select(models.ContentTag.tag_id).where(
                    models.ContentTag.content_id == entry_id,
                    models.ContentTag.content_type_id == obj.content_type_id,
                )
            )
        ).scalars().all()
    ]
    return data


@router.patch("/entries/{entry_id}", response_model=dict[str, Any])
async def update_entry(
    entry_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Entry, entry_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Entry not found")

    tag_ids = body.pop("tag_ids", None)
    old_status = obj.status  # [P2C] 判断是否发生了「变成已发布」
    old_slug = obj.slug      # [P2] slug 改了要连旧文件一起清
    new_status = body.get("status")
    for k in ("title", "slug", "content", "custom_fields", "seo", "category_id", "sort", "is_top", "is_recommended"):
        if k in body:
            setattr(obj, k, body[k])
    # 状态变更走状态机校验，避免编辑保存绕过审核链路直跳（如 draft → published）。
    if new_status is not None:
        if not state_machine.is_valid_state(new_status):
            raise HTTPException(400, "状态参数错误")
        if not state_machine.can_transition(obj.status, new_status):
            raise HTTPException(400, f"状态 {obj.status} 不能改为 {new_status}")
        obj.status = new_status
    for k in ("published_at", "scheduled_at", "expire_at"):
        if k in body:
            setattr(obj, k, _parse_dt(body[k]))
    # 单条自定义路径：显式传 None / 空串 = 取消钉死，回到规则生成
    if "url_path" in body:
        new_path = _validate_user_path(body.get("url_path"), obj.site_id)
        if new_path and new_path != obj.url_path:
            await _assert_url_path_free(db, obj.site_id, new_path, exclude_id=obj.id)
        obj.url_path = new_path

    if tag_ids is not None:
        await db.execute(
            models.ContentTag.__table__.delete().where(
                models.ContentTag.__table__.c.content_id == entry_id,
                models.ContentTag.__table__.c.content_type_id == obj.content_type_id,
            )
        )
        for tid in tag_ids:
            db.add(models.ContentTag(
                content_type_id=obj.content_type_id,
                content_id=obj.id,
                tag_id=tid,
            ))

    await db.commit()
    await db.refresh(obj)
    # 插件框架：触发 entry 更新/保存事件（失败隔离）
    try:
        await dispatch("entry.updated", entry=obj, db=db, user=current)
        await dispatch("entry.saved", entry=obj, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="entry.saved", error=str(e))
    # [P2C] 发布语义单独一个事件：entry.saved 是「存了一次」，下游 Agent 要的是「对外可见了」
    if old_status != "published" and obj.status == "published":
        try:
            await dispatch("entry.published", entry=obj, db=db, user=current)
        except Exception as e:
            log.warning("hook.dispatch_failed", hook="entry.published", error=str(e))
    # 版本控制：更新后生成新快照
    try:
        await _snapshot_version(db, obj, current.id, note="更新")
    except Exception as e:
        log.warning("version.snapshot_failed", entry_id=obj.id, error=str(e))
    # [P2] 改标题/正文/状态/分类都要让静态页失效；改 slug 连旧地址一起清
    await _purge_static(db, obj.site_id, [old_slug, obj.slug])
    return _entry_to_dict(obj)


@router.get("/entries/{entry_id}/versions", response_model=dict[str, Any])
async def list_entry_versions(entry_id: int, db: AsyncSession = Depends(get_db)):
    """版本历史列表（不含 data，保持轻量，M1·P0 版本控制）。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    rows = (await db.execute(
        select(models.EntryVersion)
        .where(models.EntryVersion.entry_id == entry_id)
        .order_by(models.EntryVersion.version.desc())
    )).scalars().all()
    return {
        "items": [_version_to_dict(v, include_data=False) for v in rows],
        "total": len(rows),
    }


@router.get("/entries/{entry_id}/versions/diff", response_model=dict[str, Any])
async def diff_entry_versions(
    entry_id: int,
    from_version: int | None = Query(None, alias="from"),
    to_version: int | None = Query(None, alias="to"),
    db: AsyncSession = Depends(get_db),
):
    """两个版本快照之间的差异（M1·P0 版本控制）。

    审核人不必整篇重读：给出「改了几段、哪几段、哪些字段变了」。
    默认取最新两个版本；只给 ``to`` 时自动向前找最近的一版。

    注意：本端点必须注册在 ``/versions/{version}`` 之前 ——
    后者把路径段当 int 解析，先注册会把 ``diff`` 抢走并回 422。
    """
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")

    rows = (
        await db.execute(
            select(models.EntryVersion)
            .where(models.EntryVersion.entry_id == entry_id)
            .order_by(models.EntryVersion.version.asc())
        )
    ).scalars().all()
    if not rows:
        raise HTTPException(404, "该条目还没有版本快照，无法比对")

    by_version = {v.version: v for v in rows}
    newest = rows[-1].version

    if to_version is None:
        to_version = newest
    if to_version not in by_version:
        raise HTTPException(404, f"Version {to_version} not found")

    if from_version is None:
        older = [v for v in by_version if v < to_version]
        if not older:
            raise HTTPException(409, f"v{to_version} 是最早的版本，没有可比对的上一版")
        from_version = max(older)
    if from_version not in by_version:
        raise HTTPException(404, f"Version {from_version} not found")
    if from_version == to_version:
        raise HTTPException(400, "不能和同一个版本比对")

    left = by_version[from_version]
    right = by_version[to_version]

    def _meta(v: models.EntryVersion) -> dict[str, Any]:
        return {
            "version": v.version,
            "kind": "version",
            "created_at": v.created_at.isoformat() if v.created_at else None,
            "created_by": v.created_by,
            "note": v.note,
        }

    return version_diff.build_payload(
        _meta(left), left.data or {}, _meta(right), right.data or {}
    )


@router.get("/entries/{entry_id}/versions/{version}", response_model=dict[str, Any])
async def get_entry_version(entry_id: int, version: int, db: AsyncSession = Depends(get_db)):
    """单个版本快照详情。"""
    v = (await db.execute(
        select(models.EntryVersion).where(
            models.EntryVersion.entry_id == entry_id,
            models.EntryVersion.version == version,
        )
    )).scalar_one_or_none()
    if not v:
        raise HTTPException(404, "Version not found")
    return _version_to_dict(v, include_data=True)


@router.post("/entries/{entry_id}/restore/{version}", response_model=dict[str, Any])
async def restore_entry_version(
    entry_id: int,
    version: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """回滚到指定版本：先快照当前状态（回滚可回滚），再覆盖内容。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    v = (await db.execute(
        select(models.EntryVersion).where(
            models.EntryVersion.entry_id == entry_id,
            models.EntryVersion.version == version,
        )
    )).scalar_one_or_none()
    if not v:
        raise HTTPException(404, f"Version {version} not found")

    # 先快照当前状态（回滚本身也是可回滚的）
    old_slug = entry.slug  # [P2] 回滚可能把 slug 改回去，旧地址的静态页要一起清
    try:
        await _snapshot_version(db, entry, current.id, note=f"回滚前 v{version}")
    except Exception as e:
        log.warning("version.snapshot_failed", entry_id=entry.id, error=str(e))

    data = v.data or {}
    for k in ("slug", "title", "content", "custom_fields", "seo", "category_id", "status", "sort"):
        if k in data:
            setattr(entry, k, data[k])
    for k in ("published_at", "scheduled_at", "expire_at"):
        if data.get(k):
            from datetime import datetime as _dt
            try:
                setattr(entry, k, _dt.fromisoformat(data[k]))
            except ValueError:
                setattr(entry, k, None)
    await db.commit()
    await db.refresh(entry)
    # 版本控制：回滚后追加一条"回滚自 vN"快照
    try:
        await _snapshot_version(db, entry, current.id, note=f"回滚自 v{version}")
    except Exception as e:
        log.warning("version.snapshot_failed", entry_id=entry.id, error=str(e))
    # [P2] 回滚后内容变了，静态页必须重建
    await _purge_static(db, entry.site_id, [old_slug, entry.slug])
    return _entry_to_dict(entry)


@router.post("/entries/{entry_id}/copy-to-site", summary="复制条目到其他站点")
async def copy_entry_to_site(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """把条目复制到目标站点：正文 / 标题 / 封面（content）/ SEO 一并复制，
    ai_origin=copy、状态 draft、分类留空（分类是站内结构，不跨站带）。
    可选 translate=1：复制后对目标站副本跑多语言翻译，产出译文草稿。
    目标站存在性与权限校验：复制不改来源站，目标站通过 site_scope_for 包裹
    写入（strict 模式下 cms_entries 写入会被强制归属目标站）。
    """
    from cenkor_admin.core.site_scope import site_scope_bypass, site_scope_for

    target_site_id = body.get("site_id")
    translate = bool(body.get("translate", False))
    if not target_site_id or int(target_site_id) <= 0:
        raise HTTPException(status_code=400, detail="site_id 必填（目标站点）")
    target_site_id = int(target_site_id)

    # 源条目读取：可能在非本站上下文打开（如列表跨站勾选），bypass 保证能读到
    with site_scope_bypass():
        src = await db.get(models.Entry, entry_id)
    if not src or src.deleted_at:
        raise HTTPException(status_code=404, detail=f"条目 {entry_id} 不存在")
    if src.site_id == target_site_id:
        raise HTTPException(status_code=400, detail="目标站点与来源站点相同，无需复制")

    with site_scope_bypass():
        target = (
            await db.execute(select(models.Site).where(models.Site.id == target_site_id))
        ).scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail=f"目标站点 {target_site_id} 不存在")

    # 目标站 slug 冲突：加 -copy-2/-copy-3 后缀避开（bypass：目标站可能不是当前站）
    base_slug = src.slug or ""
    slug = base_slug
    n = 2
    with site_scope_bypass():
        while slug:
            dup = (
                await db.execute(
                    select(models.Entry.id).where(
                        models.Entry.site_id == target_site_id,
                        models.Entry.slug == slug,
                        models.Entry.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if dup is None:
                break
            slug = f"{base_slug}-copy-{n}"
            n += 1

    copied = models.Entry(
        site_id=target_site_id,
        content_type_id=src.content_type_id,
        slug=slug or None,
        url_path=None,  # 手填路径全站唯一，复制不带走
        title=src.title,
        content=src.content or {},
        custom_fields=src.custom_fields or {},
        seo=src.seo or {},
        category_id=None,
        status="draft",
        author_id=current.id,
        sort=src.sort,
        ai_origin="copy",
    )

    trans = {}
    with site_scope_for(target_site_id):
        db.add(copied)
        await db.flush()
        if translate:
            from cenkor_admin.apps.cms.ai import copilot as ai_copilot

            langs = [str(lg) for lg in (body.get("langs") or []) if str(lg).strip()][:10]
            if langs:
                try:
                    trans = await ai_copilot.translate_entry(
                        db,
                        copied,
                        langs,
                        created_by=current.id,
                        overwrite=bool(body.get("overwrite", False)),
                    )
                except Exception as exc:
                    log.warning("copy_to_site.translate_failed", error=str(exc))
                    trans = {"error": str(exc)[:300]}
        await db.commit()

    return {
        "copied_id": copied.id,
        "entry": _entry_to_dict(copied),
        "target_site_id": target_site_id,
        "translate": trans,
    }


@router.delete("/entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    obj = await db.get(models.Entry, entry_id)
    if not obj or obj.deleted_at:
        raise HTTPException(404, "Entry not found")
    await db.execute(
        update(models.Entry).where(models.Entry.id == entry_id).values(deleted_at=func.now())
    )
    await db.commit()
    # 插件框架：触发 entry 删除事件
    try:
        await dispatch("entry.deleted", entry_id=entry_id, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="entry.deleted", error=str(e))
    # [P2] 软删后公开页立即 404，静态文件必须撤掉，否则链接永远能开
    await _purge_static(db, obj.site_id, [obj.slug])


@router.post("/entries/batch-delete", status_code=200)
async def batch_delete_entries(body: dict, db: AsyncSession = Depends(get_db)):
    ids = body.get("ids") or []
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, "ids 必须是非空数组")
    rows = (await db.execute(
        select(models.Entry.slug, models.Entry.site_id).where(models.Entry.id.in_(ids))
    )).all()
    await db.execute(
        update(models.Entry).where(models.Entry.id.in_(ids)).values(deleted_at=func.now())
    )
    await db.commit()
    for site_id in {r.site_id for r in rows}:
        await _purge_static(db, site_id, [r.slug for r in rows if r.site_id == site_id])
    return {"deleted": len(ids)}


@router.post("/entries/batch-status", status_code=200)
async def batch_update_entry_status(body: dict, db: AsyncSession = Depends(get_db)):
    ids = body.get("ids") or []
    new_status = body.get("status")
    flags = {k: body[k] for k in ("is_top", "is_recommended") if k in body}
    if not isinstance(ids, list) or not ids or (not new_status and not flags):
        raise HTTPException(400, "参数错误")
    if new_status and not state_machine.is_valid_state(new_status):
        raise HTTPException(400, "状态参数错误")

    # 逐条走状态机校验：非法迁移的条目跳过并记入 failed，不回滚整批；
    # 避免批量直写绕过审核链路（如 draft → published）。
    updated: list[int] = []
    failed: list[dict[str, Any]] = []
    entries: list[models.Entry] = []
    for eid in ids:
        entry = await db.get(models.Entry, eid)
        if entry is None or entry.deleted_at:
            failed.append({"id": eid, "reason": "不存在或已删除"})
            continue
        if new_status and not state_machine.can_transition(entry.status, new_status):
            failed.append(
                {"id": eid, "reason": f"状态 {entry.status} 不能改为 {new_status}"}
            )
            continue
        if new_status:
            entry.status = new_status
        for k, v in flags.items():
            setattr(entry, k, bool(v))
        entries.append(entry)
        updated.append(eid)

    await db.commit()
    # [P2] 批量下线要撤静态页；改状态/置顶/推荐都要让列表页下次访问重建
    for site_id in {e.site_id for e in entries}:
        await _purge_static(
            db, site_id, [e.slug for e in entries if e.site_id == site_id]
        )
    result: dict[str, Any] = {"updated": len(updated), "failed": failed}
    if new_status:
        result["status"] = new_status
    result.update(flags)
    return result


# ---- 定时发布调度：手动触发（M2·P1 2.5） ----
@router.post("/entries/scheduler/run", status_code=200)
async def run_entry_scheduler(
    current: auth_models.User = Depends(get_current_user),
):
    """立即执行一次定时发布/下线扫描（用于调试或手动触发）。"""
    from cenkor_admin.core.scheduler import scheduler_tick
    return await scheduler_tick()


# ============================================================
# M2·P1 站内全文搜索 / 批量导入 / 发布工作流
# ============================================================

@router.get("/search", response_model=dict[str, Any])
async def search_entries(
    q: str = Query(..., min_length=1, description="关键词"),
    db: AsyncSession = Depends(get_db),
    content_type_key: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """全文搜索（管理端）：匹配标题 / slug / 正文 / 自定义字段文本。"""
    like = f"%{q}%"
    conds = [
        models.Entry.deleted_at.is_(None),
        or_(
            models.Entry.title.ilike(like),
            models.Entry.slug.ilike(like),
            cast(models.Entry.content, Text).ilike(like),
            cast(models.Entry.custom_fields, Text).ilike(like),
        ),
    ]
    if content_type_key:
        ct = (await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )).scalar_one_or_none()
        if ct:
            conds.append(models.Entry.content_type_id == ct.id)
    if status_filter:
        conds.append(models.Entry.status == status_filter)
    stmt = select(models.Entry).where(*conds).order_by(models.Entry.updated_at.desc())
    data = await paginate(db, stmt, page=page, page_size=page_size)
    return {
        "items": [_entry_to_dict(e) for e in data["items"]],
        "total": data["total"],
        "page": data["page"],
        "page_size": data["page_size"],
    }


@router.post("/entries/import", status_code=200)
async def import_entries(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """批量导入（M2·P1 2.3）：支持 JSON 数组 或 CSV 字符串。

    body 结构：
      content_type_key: 目标内容类型 key
      items: [{title, slug?, content?, custom_fields?, category_id?, status?,
               published_at?, scheduled_at?, expire_at?, sort?}, ...]
      csv:   "title,slug\\n标题一,slug-one\\n..."（与 items 二选一）
      upsert: true（默认）时按 slug 更新已存在条目，否则视为重复跳过
    """
    ct_key = body.get("content_type_key")
    if not ct_key:
        raise HTTPException(400, "content_type_key required")
    ct = (await db.execute(
        select(models.ContentType).where(models.ContentType.key == ct_key)
    )).scalar_one_or_none()
    if not ct:
        raise HTTPException(404, f"Content type '{ct_key}' not found")

    raw_items: list[dict] = list(body.get("items") or [])
    csv_text = body.get("csv")
    if csv_text:
        import csv as _csv
        import io as _io
        reader = _csv.DictReader(_io.StringIO(csv_text))
        raw_items = [dict(row) for row in reader]
    if not raw_items:
        raise HTTPException(400, "items 或 csv 不能为空")

    upsert = bool(body.get("upsert", True))
    results: list[dict[str, Any]] = []
    created = updated = failed = 0
    for i, item in enumerate(raw_items, 1):
        try:
            title = item.get("title")
            if not title:
                raise ValueError("title 必填")
            slug = item.get("slug") or None
            existing = None
            if slug and upsert:
                existing = (await db.execute(
                    select(models.Entry).where(
                        models.Entry.content_type_id == ct.id,
                        models.Entry.slug == slug,
                        models.Entry.deleted_at.is_(None),
                    )
                )).scalar_one_or_none()
            if existing:
                for k in ("title", "content", "custom_fields", "seo", "category_id", "status", "sort"):
                    if k in item:
                        setattr(existing, k, item[k])
                for k in ("published_at", "scheduled_at", "expire_at"):
                    if k in item:
                        setattr(existing, k, _parse_dt(item[k]))
                await db.commit()
                await db.refresh(existing)
                with contextlib.suppress(Exception):
                    await _snapshot_version(db, existing, current.id, note="批量导入更新")
                await _purge_static(db, existing.site_id, [existing.slug])
                updated += 1
                results.append({"row": i, "ok": True, "action": "updated", "id": existing.id})
            else:
                obj = models.Entry(
                    content_type_id=ct.id,
                    slug=slug,
                    title=title,
                    content=item.get("content", {}),
                    custom_fields=item.get("custom_fields", {}),
                    seo=item.get("seo"),
                    category_id=item.get("category_id"),
                    status=item.get("status", "draft"),
                    author_id=current.id,
                    published_at=_parse_dt(item.get("published_at")),
                    scheduled_at=_parse_dt(item.get("scheduled_at")),
                    expire_at=_parse_dt(item.get("expire_at")),
                    sort=item.get("sort", 0),
                )
                db.add(obj)
                await db.commit()
                await db.refresh(obj)
                with contextlib.suppress(Exception):
                    await _snapshot_version(db, obj, current.id, note="批量导入创建")
                await _purge_static(db, obj.site_id, [obj.slug])
                created += 1
                results.append({"row": i, "ok": True, "action": "created", "id": obj.id})
        except Exception as e:
            failed += 1
            log.warning("cms.bulk_import_row_failed", row=i, error=str(e))
            results.append({"row": i, "ok": False, "error": "导入失败，详见服务端日志"})
    return {
        "total": len(raw_items), "created": created,
        "updated": updated, "failed": failed, "results": results,
    }


# ---- 发布工作流（M2·P1 2.4）----
async def _write_review_log(
    db: AsyncSession, *, entry_id: int, old: str, new: str,
    action: str, reviewer_id: int | None, comment: str | None = None,
) -> None:
    """仅将审批记录加入 session（由调用方统一 commit，保证原子性）。"""
    db.add(models.EntryReviewLog(
        entry_id=entry_id, from_status=old, to_status=new,
        action=action, reviewer_id=reviewer_id, comment=comment,
    ))


@router.post("/entries/{entry_id}/submit-review", response_model=dict[str, Any])
async def submit_entry_for_review(
    entry_id: int,
    body: dict | None = None,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """提交审核：draft / rejected / archived / approved → pending_review。body 可选 {comment}。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    if not state_machine.can_transition(entry.status, state_machine.PENDING_REVIEW):
        raise HTTPException(400, f"当前状态 {entry.status} 不能提交审核")

    # 敏感词拦截放在「提交审核」而不是保存草稿：草稿阶段拦人等于不让人写字，
    # 真正要守住的是「别把禁用词发出去」这一步。
    from cenkor_admin.apps.cms.sensitive_service import check_text as _check_sensitive

    _hit = await _check_sensitive(
        db,
        entry.site_id or 1,
        f"{entry.title or ''}\n{entry.content or ''}",
    )
    if _hit["blocked"]:
        _words = "、".join(h["word"] for h in _hit["hits"] if h["level"] == "block")
        raise HTTPException(422, f"含禁用词：{_words}，请修改后再提交")

    old = entry.status
    entry.status = state_machine.PENDING_REVIEW
    await _write_review_log(
        db, entry_id=entry_id, old=old, new="pending_review", action="submit",
        reviewer_id=current.id, comment=(body or {}).get("comment"),
    )
    await db.commit()
    await db.refresh(entry)
    # 事件派发放在 commit 之后：审核记录已落库，通知失败重试也不会重复提交
    try:
        await dispatch("entry.submitted", entry=entry, db=db, user=current)
    except Exception as e:
        log.warning("hook.dispatch_failed", hook="entry.submitted", error=str(e))
    return _entry_to_dict(entry)


@router.post("/entries/{entry_id}/review", response_model=dict[str, Any])
async def review_entry(
    entry_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(require_permission("cms:entry:review")),
):
    """审批：body {action: approve|reject, comment?}。approve→approved/published，reject→rejected。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    if entry.status != state_machine.PENDING_REVIEW:
        raise HTTPException(400, f"当前状态 {entry.status} 不在待审核")
    action = body.get("action")
    if action not in ("approve", "reject"):
        raise HTTPException(400, "action 必须是 approve / reject")
    old = entry.status
    if action == "approve":
        # 排期在未来 → 审核通过但先不上线，交给调度器到点发布。
        # 这里必须落 approved 而不是 published：调度器只认 approved，
        # 直接发布等于把运营设的排期吞掉，「审核 + 定时发布」就断成两截。
        if entry.scheduled_at and entry.scheduled_at > datetime.now(UTC):
            target = state_machine.APPROVED
        else:
            target = state_machine.PUBLISHED
        state_machine.ensure_transition(old, target)
        entry.status = target
        if target == state_machine.PUBLISHED and not entry.published_at:
            entry.published_at = datetime.now(UTC)
    else:
        # 驳回落独立 rejected 态（不再退回 draft）：保留驳回记录与备注，
        # 运营修改后可重新提交审核。
        target = state_machine.REJECTED
        state_machine.ensure_transition(old, target)
        entry.status = target
    await _write_review_log(
        db, entry_id=entry_id, old=old, new=entry.status, action=action,
        reviewer_id=current.id, comment=body.get("comment"),
    )
    await db.commit()
    await db.refresh(entry)
    # [P2C] 只有真正上线才算一次对外发布；排期等待中的不算
    if action == "approve" and entry.status == "published":
        try:
            await dispatch("entry.published", entry=entry, db=db, user=current)
        except Exception as e:
            log.warning("hook.dispatch_failed", hook="entry.published", error=str(e))
    # [P2] 审核通过 = 对外可见，静态页要重建；驳回则要撤掉
    await _purge_static(db, entry.site_id, [entry.slug])
    return _entry_to_dict(entry)


@router.get("/entries/{entry_id}/review-log", response_model=dict[str, Any])
async def list_entry_review_log(entry_id: int, db: AsyncSession = Depends(get_db)):
    """审批时间线。"""
    rows = (await db.execute(
        select(models.EntryReviewLog)
        .where(models.EntryReviewLog.entry_id == entry_id)
        .order_by(models.EntryReviewLog.id.desc())
    )).scalars().all()
    return {
        "items": [{
            "id": r.id, "action": r.action,
            "from_status": r.from_status, "to_status": r.to_status,
            "reviewer_id": r.reviewer_id, "comment": r.comment,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        } for r in rows],
        "total": len(rows),
    }


# ============================================================
# 多语言 i18n（M1·P0）
# ============================================================

@router.get("/languages", response_model=dict[str, Any])
async def list_languages(db: AsyncSession = Depends(get_db)):
    """语言列表（默认语言置顶）。"""
    rows = (await db.execute(
        select(models.Language).order_by(models.Language.is_default.desc(), models.Language.sort, models.Language.id)
    )).scalars().all()
    return {"items": [_language_to_dict(l) for l in rows], "total": len(rows)}


@router.post("/languages", response_model=dict[str, Any], status_code=status.HTTP_201_CREATED)
async def create_language(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """新增语言。code 示例：en-US / zh-CN / ja-JP。"""
    code = body.get("code")
    name = body.get("name")
    if not code or not name:
        raise HTTPException(400, "code and name required")
    existing = await db.execute(select(models.Language).where(models.Language.code == code))
    if existing.scalar_one_or_none():
        raise HTTPException(409, f"Language '{code}' 已存在")
    if body.get("is_default"):
        await db.execute(update(models.Language).values(is_default=False))
    obj = models.Language(
        code=code, name=name,
        flag=body.get("flag"),
        is_default=body.get("is_default", False),
        enabled=body.get("enabled", True),
        sort=body.get("sort", 0),
    )
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return _language_to_dict(obj)


@router.patch("/languages/{code}", response_model=dict[str, Any])
async def update_language(
    code: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """更新语言（设为默认时自动取消其它默认）。"""
    obj = (await db.execute(select(models.Language).where(models.Language.code == code))).scalar_one_or_none()
    if not obj:
        raise HTTPException(404, "Language not found")
    if body.get("is_default"):
        await db.execute(update(models.Language).values(is_default=False))
    for k in ("name", "flag", "is_default", "enabled", "sort"):
        if k in body:
            setattr(obj, k, body[k])
    await db.commit()
    await db.refresh(obj)
    return _language_to_dict(obj)


@router.delete("/languages/{code}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_language(
    code: str,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """删除语言（默认语言不可删；同时清理其翻译）。"""
    obj = (await db.execute(select(models.Language).where(models.Language.code == code))).scalar_one_or_none()
    if not obj:
        raise HTTPException(404, "Language not found")
    if obj.is_default:
        raise HTTPException(400, "不能删除默认语言")
    await db.execute(delete(models.EntryTranslation).where(models.EntryTranslation.lang == code))
    await db.delete(obj)
    await db.commit()


@router.get("/entries/{entry_id}/translations", response_model=dict[str, Any])
async def list_entry_translations(entry_id: int, db: AsyncSession = Depends(get_db)):
    """条目已保存的翻译列表。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    rows = (await db.execute(
        select(models.EntryTranslation).where(models.EntryTranslation.entry_id == entry_id)
    )).scalars().all()
    return {"items": [_translation_to_dict(t) for t in rows], "total": len(rows)}


@router.put("/entries/{entry_id}/translations/{lang}", response_model=dict[str, Any])
async def upsert_entry_translation(
    entry_id: int,
    lang: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """保存/覆盖某语言的翻译。field_values: {title, content, custom_fields, slug}。"""
    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    row = (await db.execute(
        select(models.EntryTranslation).where(
            models.EntryTranslation.entry_id == entry_id,
            models.EntryTranslation.lang == lang,
        )
    )).scalar_one_or_none()
    field_values = body.get("field_values") or {}
    status_ = body.get("status", "draft")
    if row:
        row.field_values = field_values
        row.status = status_
        row.created_by = current.id
    else:
        row = models.EntryTranslation(
            entry_id=entry_id, lang=lang,
            field_values=field_values, status=status_,
            created_by=current.id,
        )
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return _translation_to_dict(row)


@router.delete("/entries/{entry_id}/translations/{lang}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry_translation(
    entry_id: int,
    lang: str,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """删除某条翻译（回到默认语言）。"""
    row = (await db.execute(
        select(models.EntryTranslation).where(
            models.EntryTranslation.entry_id == entry_id,
            models.EntryTranslation.lang == lang,
        )
    )).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Translation not found")
    await db.delete(row)
    await db.commit()


# ============================================================
# 暂存预览（M4·P3 4.4 staging）
# ============================================================
@router.post("/entries/{entry_id}/preview", response_model=dict[str, Any])
async def create_entry_preview(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """为草稿/已通过内容生成暂存预览链接（复用未过期的，7 天有效期）。"""
    import secrets as _secrets
    from datetime import timedelta as _td

    entry = await db.get(models.Entry, entry_id)
    if not entry or entry.deleted_at:
        raise HTTPException(404, "Entry not found")
    if entry.status == "published":
        raise HTTPException(400, "内容已发布，无需预览（请直接访问正式页面）")
    now = datetime.now(UTC)
    existing = (await db.execute(
        select(models.EntryPreview).where(
            models.EntryPreview.entry_id == entry_id,
            models.EntryPreview.expires_at.is_not(None),
            models.EntryPreview.expires_at > now,
        ).order_by(models.EntryPreview.id.desc())
    )).scalars().first()
    if existing:
        token, expires_at = existing.token, existing.expires_at
    else:
        token = _secrets.token_hex(32)
        expires_at = now + _td(days=7)
        db.add(models.EntryPreview(
            entry_id=entry_id, token=token, created_by=current.id, expires_at=expires_at,
        ))
        await db.commit()
    return {
        "token": token,
        "url": f"/api/v1/public/preview/{token}",
        "json_url": f"/api/v1/public/preview/{token}.json",
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


@router.delete("/entries/{entry_id}/preview", status_code=200)
async def revoke_entry_preview(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    current: auth_models.User = Depends(get_current_user),
):
    """撤销该条目的全部暂存预览。"""
    rows = (await db.execute(
        select(models.EntryPreview).where(models.EntryPreview.entry_id == entry_id)
    )).scalars().all()
    for r in rows:
        await db.delete(r)
    await db.commit()
    return {"revoked": len(rows)}


# ============================================================
# Field Types (metadata endpoint)
# ============================================================
@router.get("/field-types", response_model=dict[str, Any])
async def list_field_types():
    from cenkor_admin.apps.cms.field_types import FIELD_DEFAULTS, NEEDS_OPTIONS, VALIDATION_RULES
    return {
        "types": FIELD_TYPES,
        "defaults": FIELD_DEFAULTS,
        "validation_rules": VALIDATION_RULES,
        "needs_options": list(NEEDS_OPTIONS),
    }


# ============================================================
# Helpers
# ============================================================

def _category_to_dict(c: models.Category) -> dict:
    return {
        "id": c.id,
        "content_type_id": c.content_type_id,
        "parent_id": c.parent_id,
        "slug": c.slug,
        "name": c.name,
        "icon": c.icon,
        "color": c.color,
        "sort": c.sort,
        "status": c.status,
        "url_pattern": c.url_pattern,
        "article_pattern": getattr(c, "article_pattern", None),
        "template": getattr(c, "template", None),
        "description": getattr(c, "description", None),
        "seo": getattr(c, "seo", None) or {},
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "updated_at": c.updated_at.isoformat() if c.updated_at else None,
    }


def _tag_to_dict(t: models.Tag) -> dict:
    return {
        "id": t.id,
        "content_type_id": t.content_type_id,
        "slug": t.slug,
        "name": t.name,
        "color": t.color,
        "url_pattern": t.url_pattern,
    }


def _language_to_dict(l: models.Language) -> dict:
    return {
        "id": l.id,
        "code": l.code,
        "name": l.name,
        "flag": l.flag,
        "is_default": l.is_default,
        "enabled": l.enabled,
        "sort": l.sort,
        "created_at": l.created_at.isoformat() if l.created_at else None,
        "updated_at": l.updated_at.isoformat() if l.updated_at else None,
    }


def _translation_to_dict(t: models.EntryTranslation) -> dict:
    return {
        "id": t.id,
        "entry_id": t.entry_id,
        "lang": t.lang,
        "field_values": t.field_values or {},
        "status": t.status,
        "created_by": t.created_by,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


def _version_to_dict(v: models.EntryVersion, include_data: bool = True) -> dict:
    d = {
        "id": v.id,
        "entry_id": v.entry_id,
        "version": v.version,
        "created_by": v.created_by,
        "note": v.note,
        "created_at": v.created_at.isoformat() if v.created_at else None,
    }
    if include_data:
        d["data"] = v.data or {}
    return d


def _entry_to_dict(e: models.Entry) -> dict:
    return {
        "id": e.id,
        "site_id": getattr(e, "site_id", None),
        "content_type_id": e.content_type_id,
        "slug": e.slug,
        "title": e.title,
        "content": e.content or {},
        "custom_fields": e.custom_fields or {},
        "category_id": e.category_id,
        "status": e.status,
        "author_id": e.author_id,
        "published_at": e.published_at.isoformat() if e.published_at else None,
        "scheduled_at": e.scheduled_at.isoformat() if e.scheduled_at else None,
        "expire_at": e.expire_at.isoformat() if e.expire_at else None,
        "sort": e.sort,
        "is_top": bool(getattr(e, "is_top", False)),
        "is_recommended": bool(getattr(e, "is_recommended", False)),
        "view_count": e.view_count,
        "url_path": e.url_path,
        "seo": e.seo or {},
        "ai_origin": getattr(e, "ai_origin", None),
        "ai_generation_id": getattr(e, "ai_generation_id", None),
        "origin": getattr(e, "origin", None),
        "member_id": getattr(e, "member_id", None),
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "updated_at": e.updated_at.isoformat() if e.updated_at else None,
    }


def _build_category_tree(categories: list[models.Category], parent_id: int | None = None) -> list[dict]:
    result = []
    for c in categories:
        if c.parent_id == parent_id:
            node = _category_to_dict(c)
            node["children"] = _build_category_tree(categories, c.id)
            result.append(node)
    return result


# ============================================================
# 兼容层：将旧的 /cms/products 等 API 转发到 cms_entries
# ============================================================

@router.get("/products", response_model=dict[str, Any])
async def compat_list_products(
    db: AsyncSession = Depends(get_db),
    line: str | None = None,
    status: str = "published",
    search: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """兼容旧 API：/cms/products → cms_entries(content_type_key=product)"""
    ct = (await db.execute(
        select(models.ContentType).where(models.ContentType.key == "product")
    )).scalar_one_or_none()
    if not ct:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    conds = [
        models.Entry.content_type_id == ct.id,
        models.Entry.status == status,
        models.Entry.deleted_at.is_(None),
    ]
    if search:
        conds.append(models.Entry.title.ilike(f"%{search}%"))

    stmt = (
        select(models.Entry)
        .where(*conds)
        .order_by(models.Entry.sort, models.Entry.id.desc())
    )
    data = await paginate(db, stmt, page=page, page_size=page_size)

    items = []
    for e in data["items"]:
        # 转回 Product 格式
        c = e.content or {}
        items.append({
            "id": e.id,
            "key": e.slug,
            "name": c.get("name") or e.title,
            "chinese_name": c.get("chinese_name"),
            "slug": e.slug,
            "tagline": c.get("tagline", ""),
            "line": c.get("line", line or "enterprise"),
            "stack": c.get("stack", ""),
            "desc": c.get("desc", ""),
            "features": c.get("features", []),
            "is_flagship": c.get("is_flagship", False),
            "is_open_source": c.get("is_open_source", False),
            "github_url": c.get("github_url"),
            "demo_url": c.get("demo_url"),
            "website_url": c.get("website_url"),
            "license": c.get("license"),
            "sort": e.sort,
            "status": e.status,
            "custom_fields": e.custom_fields or {},
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
        })

    return {"items": items, "total": data["total"], "page": data["page"], "page_size": data["page_size"]}


@router.get("/products/{product_id}", response_model=dict[str, Any])
async def compat_get_product(product_id: int, db: AsyncSession = Depends(get_db)):
    """兼容旧 API：/cms/products/{id}"""
    ct = (await db.execute(
        select(models.ContentType).where(models.ContentType.key == "product")
    )).scalar_one_or_none()
    if not ct:
        raise HTTPException(404, "Product not found")

    e = (await db.execute(
        select(models.Entry).where(
            models.Entry.id == product_id,
            models.Entry.content_type_id == ct.id,
            models.Entry.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if not e:
        raise HTTPException(404, "Product not found")

    c = e.content or {}
    return {
        "id": e.id,
        "key": e.slug,
        "name": c.get("name") or e.title,
        "chinese_name": c.get("chinese_name"),
        "slug": e.slug,
        "tagline": c.get("tagline", ""),
        "line": c.get("line", "enterprise"),
        "stack": c.get("stack", ""),
        "desc": c.get("desc", ""),
        "features": c.get("features", []),
        "is_flagship": c.get("is_flagship", False),
        "is_open_source": c.get("is_open_source", False),
        "github_url": c.get("github_url"),
        "demo_url": c.get("demo_url"),
        "website_url": c.get("website_url"),
        "license": c.get("license"),
        "sort": e.sort,
        "status": e.status,
        "custom_fields": e.custom_fields or {},
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "updated_at": e.updated_at.isoformat() if e.updated_at else None,
    }
