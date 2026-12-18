"""后台广告位管理接口（受保护，登录 + 站点权限）。

挂载前缀 ``/cms/ads``：

- ``/slots``                 坑位 Slot CRUD（code 上线后不可改）
- ``/slots/{id}``            修改 / 删除坑位
- ``/slots/{id}/creatives``  某坑位下创意列表 / 新建
- ``/creatives/{id}``        创意改 / 删

鉴权与站点隔离由外层依赖（get_current_user + cms_permission_guard）和
``current_site_id`` 上下文完成；本层只做参数校验与 400/404 映射。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import ads_service
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()


def _site() -> int:
    return current_site_id() or 1


@router.get("/slots", summary="坑位列表（含创意数与合计曝光点击）")
async def list_slots(
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    return {"items": await ads_service.list_slots(db, site_id=_site())}


@router.post("/slots", summary="新建坑位")
async def create_slot(
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ads_service.create_slot(
            db, site_id=_site(), payload=payload, user_id=user.id
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/slots/{slot_id}", summary="修改坑位（code 不可改）")
async def update_slot(
    slot_id: int = Path(...),
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ads_service.update_slot(
            db, site_id=_site(), slot_id=slot_id, payload=payload
        )
    except ValueError as exc:
        raise HTTPException(404 if "不存在" in str(exc) else 400, str(exc)) from exc


@router.delete("/slots/{slot_id}", summary="删除坑位（连带创意）")
async def delete_slot(
    slot_id: int = Path(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        await ads_service.delete_slot(db, site_id=_site(), slot_id=slot_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(404 if "不存在" in str(exc) else 400, str(exc)) from exc


@router.get("/slots/{slot_id}/creatives", summary="某坑位下的创意列表")
async def list_creatives(
    slot_id: int = Path(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        items = await ads_service.list_creatives(db, site_id=_site(), slot_id=slot_id)
        return {"items": items}
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/slots/{slot_id}/creatives", summary="新建创意")
async def create_creative(
    slot_id: int = Path(...),
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ads_service.create_creative(
            db, site_id=_site(), slot_id=slot_id, payload=payload, user_id=user.id
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/creatives/{creative_id}", summary="修改创意")
async def update_creative(
    creative_id: int = Path(...),
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await ads_service.update_creative(
            db, site_id=_site(), creative_id=creative_id, payload=payload
        )
    except ValueError as exc:
        raise HTTPException(404 if "不存在" in str(exc) else 400, str(exc)) from exc


@router.delete("/creatives/{creative_id}", summary="删除创意")
async def delete_creative(
    creative_id: int = Path(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        await ads_service.delete_creative(db, site_id=_site(), creative_id=creative_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(404 if "不存在" in str(exc) else 400, str(exc)) from exc
