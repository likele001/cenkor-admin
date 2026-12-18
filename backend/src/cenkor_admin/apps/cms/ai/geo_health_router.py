"""GEO 体检接口。

只读盘点，不写库：答案卡在条目编辑页的 AI 面板里生成并保存，这里只统计
覆盖率和完整度、列出待补缺口。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms.ai import geo_health as geo_health_svc
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()


@router.get("/geo-health", summary="GEO 覆盖度体检")
async def geo_health_view(
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    return await geo_health_svc.geo_health(
        db, site_id=current_site_id() or 1, limit=limit
    )
