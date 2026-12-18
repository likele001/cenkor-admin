"""公开广告接口（匿名，访客浏览器直接调用）。

- ``GET /api/v1/public/ads?code=home_carousel``：按坑位 code 取已上架创意（脱敏）
- ``POST /api/v1/public/ads/{id}/impression``：曝光 +1
- ``POST /api/v1/public/ads/{id}/click``：点击 +1

上报失败或创意已下架一律静默忽略，不给访客报错；计数只增不减，不回传明细。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms import ads_service
from cenkor_admin.core.db import get_db

router = APIRouter()


@router.get("/ads", summary="按坑位 code 取公开创意")
async def public_ads(
    code: str = Query(..., min_length=2, max_length=64, description="坑位标识 code"),
    site_id: int = Query(default=1, ge=1),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await ads_service.public_by_code(db, site_id=site_id, code=code)
    return result


@router.post("/ads/{creative_id}/impression", summary="曝光上报", include_in_schema=False)
async def ad_impression(
    creative_id: int = Path(...),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    await ads_service.public_bump(db, creative_id=creative_id, kind="impression")
    return {"ok": True}


@router.post("/ads/{creative_id}/click", summary="点击上报", include_in_schema=False)
async def ad_click(
    creative_id: int = Path(...),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    await ads_service.public_bump(db, creative_id=creative_id, kind="click")
    return {"ok": True}
