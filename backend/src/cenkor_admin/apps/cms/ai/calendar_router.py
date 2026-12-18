"""排期日历接口。

复用 AI CMS 的登录校验，不新开权限点；日历只是读取现有条目与发布任务，
不承担写入 —— 改期、发布都在条目编辑页和分发队列里完成。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import calendar as calendar_svc
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()


@router.get("/calendar", summary="排期日历：按日分组的内容编排")
async def calendar_view(
    month: str | None = Query(default=None, description="YYYY-MM，空为本月"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    if month and not (len(month) == 7 and month[4] == "-"):
        raise HTTPException(400, "month 格式应为 YYYY-MM")
    return await calendar_svc.calendar_overview(
        db, site_id=current_site_id() or 1, month=month
    )
