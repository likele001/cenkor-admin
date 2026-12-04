"""首页装修 API。

三个动作：读当前区块、整体保存、恢复默认。保存后清一次本站首页静态缓存，
否则 nginx 会继续出旧页面 —— 后台点了保存、前台没变化，是最容易被当成
「功能没做」的那类问题。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms import home_blocks, models, static_cache
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()


def _sid() -> int:
    return current_site_id() or 1


@router.get("/home-blocks", summary="读取首页区块")
async def get_home_blocks(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    blocks = await home_blocks.load(db, _sid())
    return {"blocks": blocks}


@router.put("/home-blocks", summary="保存首页区块")
async def put_home_blocks(
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    site_id = _sid()
    blocks = await home_blocks.save(db, site_id, payload.get("blocks"))
    await static_cache.purge_site_by_id(db, site_id)
    return {"blocks": blocks}


@router.post("/home-blocks/reset", summary="首页区块恢复默认")
async def reset_home_blocks(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    site_id = _sid()
    site = (
        await db.execute(select(models.Site).where(models.Site.id == site_id))
    ).scalar_one_or_none()
    name = site.name if site is not None else ""
    desc = str((site.seo_defaults or {}).get("description") or "") if site is not None else ""
    blocks = await home_blocks.save(db, site_id, home_blocks.defaults(name, desc))
    await static_cache.purge_site_by_id(db, site_id)
    return {"blocks": blocks}
