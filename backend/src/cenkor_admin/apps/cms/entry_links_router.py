"""CMS 正文内链管理：统计 / 列表 / 删除 / 补建。

后台「内容管理 → 内链管理」的数据源。跨站查询统一 site_scope_bypass，
筛选仍由接口的 site_id 参数显式控制。
"""
from __future__ import annotations

import json
import re
import time
from html import escape
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.cms import models
from cenkor_admin.apps.cms.body_links import auto_inject_links
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import site_scope_bypass

router = APIRouter()
log = structlog.get_logger(__name__)


def _target_url(site_domain: str | None, url_path: str | None, slug: str | None) -> str:
    path = url_path or (f"/news/{slug}.html" if slug else "")
    if not path:
        return ""
    return f"https://{site_domain}{path}" if site_domain else path


@router.get("/entry-links/stats")
async def entry_link_stats(
    db: AsyncSession = Depends(get_db),
    _: Any = Depends(get_current_user),
) -> dict[str, Any]:
    """按站点统计正文内链覆盖率。"""
    with site_scope_bypass():
        rows = (
            await db.execute(
                text("""
                    select s.id as site_id, s.name as site_name, s.domain,
                           count(e.id) as entries,
                           count(e.id) filter (where exists (
                               select 1 from cms_entry_links l where l.source_entry_id = e.id
                           )) as linked_entries,
                           (select count(*) from cms_entry_links l where l.site_id = s.id) as links
                    from cms_sites s
                    left join cms_entries e
                           on e.site_id = s.id and e.status = 'published' and e.deleted_at is null
                    group by s.id, s.name, s.domain
                    order by s.id
                """)
            )
        ).mappings().all()
    items = [dict(r) for r in rows]
    return {
        "items": items,
        "total_entries": sum(r["entries"] for r in items),
        "total_linked_entries": sum(r["linked_entries"] for r in items),
        "total_links": sum(r["links"] for r in items),
    }


@router.get("/entry-links")
async def list_entry_links(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    site_id: int | None = Query(None),
    status: str | None = Query(None),
    search: str | None = Query(None),
    source_entry_id: int | None = Query(None),
    target_entry_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _: Any = Depends(get_current_user),
) -> dict[str, Any]:
    """分页查询正文内链，可按站点/状态/锚文本或文章标题筛选。"""
    src = models.Entry.__table__.alias("src_entry")
    tgt = models.Entry.__table__.alias("tgt_entry")
    site = models.Site.__table__.alias("lnk_site")
    stmt = (
        select(
            models.EntryLink.id,
            models.EntryLink.site_id,
            models.EntryLink.source_entry_id,
            models.EntryLink.target_entry_id,
            models.EntryLink.anchor_text,
            models.EntryLink.insert_after,
            models.EntryLink.status,
            models.EntryLink.created_at,
            src.c.title.label("source_title"),
            tgt.c.title.label("target_title"),
            tgt.c.slug.label("target_slug"),
            tgt.c.url_path.label("target_url_path"),
            site.c.domain.label("site_domain"),
        )
        .join(src, src.c.id == models.EntryLink.source_entry_id)
        .join(tgt, tgt.c.id == models.EntryLink.target_entry_id)
        .outerjoin(site, site.c.id == models.EntryLink.site_id)
        .order_by(models.EntryLink.id.desc())
    )
    if site_id:
        stmt = stmt.where(models.EntryLink.site_id == site_id)
    if status:
        stmt = stmt.where(models.EntryLink.status == status)
    if source_entry_id:
        stmt = stmt.where(models.EntryLink.source_entry_id == source_entry_id)
    if target_entry_id:
        stmt = stmt.where(models.EntryLink.target_entry_id == target_entry_id)
    if search:
        kw = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                models.EntryLink.anchor_text.ilike(kw),
                src.c.title.ilike(kw),
                tgt.c.title.ilike(kw),
            )
        )
    with site_scope_bypass():
        total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
        paged = stmt.offset((page - 1) * page_size).limit(page_size)
        result = (await db.execute(paged)).mappings().all()
    items = []
    for r in result:
        d = dict(r)
        d["created_at"] = d["created_at"].isoformat() if d.get("created_at") else None
        d["target_url"] = _target_url(d.pop("site_domain", None), d.pop("target_url_path", None), d.pop("target_slug", None))
        items.append(d)
    return {"items": items, "total": int(total), "page": page, "page_size": page_size}


@router.delete("/entry-links/{link_id}")
async def delete_entry_link(
    link_id: int,
    db: AsyncSession = Depends(get_db),
    _: Any = Depends(get_current_user),
) -> dict[str, Any]:
    """删除一条内链，并从源文章正文 HTML 中移除对应锚标签。"""
    with site_scope_bypass():
        obj = await db.get(models.EntryLink, link_id)
        if not obj:
            raise HTTPException(404, "Entry link not found")
        entry = await db.get(models.Entry, obj.source_entry_id)
        removed = False
        if entry and isinstance(entry.content, dict):
            content = dict(entry.content)
            html = content.get("html") or ""
            # 精确匹配本条锚文本与插入时的 URL 片段，避免误删同词的其它链接
            pattern = re.compile(
                r'<a\s+href="[^"]*"\s*>' + re.escape(escape(obj.anchor_text)) + r'</a>',
                re.IGNORECASE,
            )
            new_html, n = pattern.subn("", html, count=1)
            if n:
                content["html"] = new_html
                content["text"] = new_html
                bak = f"/root/cms_entry_link_del_bak_{time.strftime('%Y%m%d%H%M%S')}.jsonl"
                with open(bak, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"entry_id": entry.id, "link_id": link_id,
                                        "content": entry.content}, ensure_ascii=False) + "\n")
                entry.content = content
                removed = True
        await db.delete(obj)
        await db.commit()
    return {"deleted": link_id, "removed_from_html": removed}


class RebuildBody(BaseModel):
    site_id: int | None = None
    entry_id: int | None = None
    limit: int = 50


@router.post("/entry-links/rebuild")
async def rebuild_entry_links(
    body: RebuildBody,
    db: AsyncSession = Depends(get_db),
    _: Any = Depends(get_current_user),
) -> dict[str, Any]:
    """对缺少内链的已发布文章补建正文内链（幂等，跳过已有链接的文章）。"""
    limit = max(1, min(body.limit, 200))
    with site_scope_bypass():
        stmt = select(models.Entry).where(
            models.Entry.status == "published",
            models.Entry.deleted_at.is_(None),
            ~models.Entry.id.in_(select(models.EntryLink.source_entry_id).distinct()),
        )
        if body.entry_id:
            stmt = stmt.where(models.Entry.id == body.entry_id)
        elif body.site_id:
            stmt = stmt.where(models.Entry.site_id == body.site_id)
        entries = (await db.execute(stmt.order_by(models.Entry.id.desc()).limit(limit))).scalars().all()
        if not entries:
            return {"scanned": 0, "linked": 0, "inserted": 0}
        linked = inserted = 0
        for entry in entries:
            content = entry.content or {}
            html = content.get("html") or ""
            if not html:
                continue
            seo = entry.seo or {}
            if isinstance(seo, str):
                try:
                    seo = json.loads(seo)
                except ValueError:
                    seo = {}
            try:
                new_html, hits = await auto_inject_links(
                    db,
                    site_id=entry.site_id,
                    title=entry.title,
                    body_html=html,
                    seo_keywords=seo.get("keywords") or [],
                    content_type_id=entry.content_type_id,
                )
            except Exception as exc:
                log.warning("entry_links.rebuild.error", entry_id=entry.id, err=str(exc)[:200])
                continue
            if not hits:
                continue
            new_content = dict(content)
            new_content["html"] = new_html
            new_content["text"] = new_html
            entry.content = new_content
            for i in hits:
                db.add(models.EntryLink(
                    site_id=entry.site_id,
                    source_entry_id=entry.id,
                    target_entry_id=i["target_entry_id"],
                    anchor_text=i["anchor_text"],
                    insert_after=i["insert_after"],
                    status="inserted",
                ))
            linked += 1
            inserted += len(hits)
        await db.commit()
    return {"scanned": len(entries), "linked": linked, "inserted": inserted}
