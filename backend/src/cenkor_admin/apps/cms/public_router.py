"""CMS App · 公开接口（公网站点读取，无需鉴权）"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import Text, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.builder import renderer as builder_renderer
from cenkor_admin.apps.cms import (
    ab_service,
    csp,
    home_blocks,
    models,
    permalink,
    search_logs,
    static_cache,
    url_resolver,
)
from cenkor_admin.apps.cms.render import render_page
from cenkor_admin.apps.cms.template_context import (
    absolutize_pagination,
    build_pagination,
    page_url,
)
from cenkor_admin.apps.cms.toc import build_toc
from cenkor_admin.core.compat import order_nulls_last
from cenkor_admin.core.db import AsyncSessionLocal, get_db
from cenkor_admin.core.storage import s3
from cenkor_admin.core.template_engine import render_template_safe

router = APIRouter()


async def _increment_news_view_count(news_id: int) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            update(models.News)
            .where(models.News.id == news_id)
            .values(view_count=models.News.view_count + 1)
        )
        await session.commit()


async def _apply_entry_translation(db: AsyncSession, item: dict, lang: str | None) -> dict:
    """多语言 i18n：指定 lang 且存在翻译时，用翻译覆盖 title/content/custom_fields/slug。"""
    if not lang:
        return item
    tr = (
        await db.execute(
            select(models.EntryTranslation).where(
                models.EntryTranslation.entry_id == item["id"],
                models.EntryTranslation.lang == lang,
            )
        )
    ).scalar_one_or_none()
    if not tr:
        return item
    fv = tr.field_values or {}
    out = dict(item)
    for k in ("title", "slug", "content", "custom_fields"):
        if k in fv and fv[k] is not None:
            out[k] = fv[k]
    out["lang"] = lang
    return out


def _build_og(item: dict) -> dict:
    """M4·P3 4.1 Open Graph：从内容/SEO 字段推导 og 元数据。"""
    seo = item.get("seo") or {}
    content = item.get("content") or {}
    title = seo.get("og_title") or seo.get("seo_title") or item.get("title") or ""
    description = (
        seo.get("og_description")
        or seo.get("seo_description")
        or item.get("excerpt")
        or content.get("text")
        or content.get("excerpt")
        or ""
    )
    if isinstance(description, str) and len(description) > 200:
        description = description[:200] + "…"
    image = (
        seo.get("og_image")
        or item.get("cover_image")
        or content.get("image")
        or content.get("cover_image")
        or ""
    )
    return {
        "og_type": seo.get("og_type", "article"),
        "og_title": str(title or "")[:200],
        "og_description": str(description or ""),
        "og_image": image or None,
        "twitter_card": seo.get("twitter_card", "summary_large_image"),
    }


def _strip_html(text: str, limit: int = 300) -> str:
    """去 HTML 标签取纯文本（JSON-LD / llms.txt 摘要用）。"""
    import re as _re

    return _re.sub(r"<[^>]+>", " ", text or "")[:limit].strip()


_VIDEO_TAG_RE = re.compile(r'<video[^>]+src="([^"]+)"', re.I)


def _first_video_src(item: dict) -> str | None:
    """取正文里第一个 <video> 的 src（用于 og:video）。

    只认 <video> 标签，不认裸 .mp4 链接 —— 后者可能只是文中的下载引用，
    塞进 og:video 会让分享卡片显示一个跟文章无关的片子。
    """
    content = item.get("content") or {}
    html = ""
    for key in ("text", "html", "body", "content_md"):
        val = content.get(key)
        if isinstance(val, str) and val:
            html = val
            break
    if not html:
        return None
    match = _VIDEO_TAG_RE.search(html)
    return match.group(1) if match else None


def _abs_url(base: str, url: str | None) -> str | None:
    """把站内相对路径补成绝对 URL。

    `og:image` 与 JSON-LD 的 `image` 都要求绝对 URL；正文配图存的是
    `/api/v1/public/media/{id}/thumb?w=1200` 这种相对路径，原样写进 meta
    抓取端无法解析，分享卡片就是空图。
    """
    if not url:
        return None
    s = str(url).strip()
    if not s:
        return None
    if s.startswith(("http://", "https://")):
        return s
    return f"{base}/{s.lstrip('/')}"


def _geo_faq_rows(geo: dict | None) -> list[tuple[str, str]]:
    """归一化 ``seo.geo.faq`` 为 (问, 答) 列表。

    AI 生成的结构不总是干净的：可能给 dict、可能缺字段。这里只认同时有问
    有答的项，宁少不多 —— 半截问答写进 JSON-LD 会被答案引擎当成坏数据整条
    忽略，反而白丢了本该生效的结构化信息。
    """
    if not isinstance(geo, dict):
        return []
    raw = geo.get("faq")
    if not isinstance(raw, list):
        return []
    rows: list[tuple[str, str]] = []
    for it in raw[:8]:
        if not isinstance(it, dict):
            continue
        q = str(it.get("q") or it.get("question") or "").strip()
        a = str(it.get("a") or it.get("answer") or "").strip()
        if q and a:
            rows.append((q[:200], a[:1200]))
    return rows


def _geo_faq_schema(geo: dict | None) -> list[dict[str, Any]]:
    """把 (问, 答) 转成 schema.org Question 数组。"""
    return [
        {
            "@type": "Question",
            "name": q,
            "acceptedAnswer": {"@type": "Answer", "text": a},
        }
        for q, a in _geo_faq_rows(geo)
    ]


def _build_json_ld(item: dict, *, url: str | None = None, kind: str = "article") -> dict[str, Any]:
    """GEO P1-5：从内容/SEO 字段推导 schema.org JSON-LD。

    kind: article（新闻/案例/内容引擎条目）| product。字段缺失就省略，
    不编造 —— schema.org 对空值容忍，但对错误值会拉低信任分。
    """
    seo = item.get("seo") or {}
    content = item.get("content") or {}
    title = str(item.get("title") or "")
    description = (
        seo.get("seo_description")
        or seo.get("og_description")
        or _strip_html(
            str(
                content.get("excerpt")
                or content.get("desc")
                or content.get("text")
                or content.get("content_md")
                or ""
            )
        )
    )
    image = seo.get("og_image") or item.get("cover_image") or content.get("cover_image")

    if kind == "product":
        ld: dict[str, Any] = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": title,
        }
        if description:
            ld["description"] = description
        if image:
            ld["image"] = image
        if url:
            ld["url"] = url
        if item.get("website"):
            ld["sameAs"] = item["website"]
        return ld

    ld = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": title[:110],
        "inLanguage": item.get("lang") or "zh-CN",
    }
    if description:
        ld["description"] = description
    if image:
        ld["image"] = image if isinstance(image, str) else image[0]
    if item.get("published_at"):
        ld["datePublished"] = item["published_at"]
    # GEO：关键词与栏目归属，帮助生成式引擎判断主题
    keywords = seo.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [k for k in re.split(r"[,，;；]", keywords) if k.strip()]
    if keywords:
        ld["keywords"] = ", ".join(str(k).strip() for k in keywords if str(k).strip())
    category = item.get("category")
    if isinstance(category, dict):
        category = category.get("name")
    if category:
        ld["articleSection"] = str(category)[:80]
    if url:
        ld["url"] = url
    # 正文有 <video> 时补 VideoObject：schema.org 的 Article 支持 video 属性，
    # 搜索引擎用它识别「这篇内容含视频」。缺了不影响抓取，但有了更完整。
    video_src = _first_video_src(item)
    if video_src:
        ld["video"] = {
            "@type": "VideoObject",
            "contentUrl": video_src,
            "thumbnailUrl": image if isinstance(image, str) else (image[0] if image else None),
        }
    # GEO：答案引擎要的是「一句话答案 + 问答对」，不是关键词堆砌。
    # 数据来自 seo.geo（AI 生成、人工确认后写入）；没有就整段省略，
    # 公开输出对未启用 GEO 的站点保持逐字节不变。
    geo = seo.get("geo") if isinstance(seo.get("geo"), dict) else {}
    geo_answer = str(geo.get("answer") or "").strip()
    if geo_answer:
        ld["abstract"] = geo_answer[:500]
    faq_schema = _geo_faq_schema(geo)
    if faq_schema:
        ld["mainEntity"] = faq_schema
    return ld


def _render_geo_faq(rows: list[tuple[str, str]]) -> str:
    """把 GEO 问答对渲染成页面上真实可见的区块。

    不能只把问答塞进 JSON-LD：结构化数据必须对应页面上可见的内容，否则搜索
    引擎与答案引擎都会判定为无效标记，白做。样式写内联而不挂主题 CSS ——
    主题是 DB 可覆盖的，换主题就丢样式等于让这块悄悄失效。
    """
    from html import escape

    items = "".join(
        f'<div class="geo-faq-item" style="margin:0 0 18px">'
        f'<h3 style="margin:0 0 6px;font-size:16px;line-height:1.5">{escape(q)}</h3>'
        f'<p style="margin:0;font-size:15px;line-height:1.75">{escape(a)}</p>'
        f"</div>"
        for q, a in rows
    )
    return (
        '<section class="geo-faq" style="margin:40px 0 8px;padding-top:20px;'
        'border-top:1px solid rgba(16,185,129,.35)">'
        '<h2 style="margin:0 0 16px;font-size:18px">常见问题</h2>'
        f"{items}</section>"
    )


# ============================================================
# 公共内容类型 API
# ============================================================


@router.get("/content-types", response_model=list[dict[str, Any]])
async def get_public_content_types(
    db: AsyncSession = Depends(get_db),
):
    """获取所有激活的公开内容类型（供 portal-web 头部切换使用）"""
    result = await db.execute(
        select(models.ContentType)
        .where(models.ContentType.deleted_at.is_(None))
        .order_by(models.ContentType.id)
    )
    items = result.scalars().all()
    return [
        {
            "key": ct.key,
            "name": ct.name,
            "icon": ct.icon or "",
        }
        for ct in items
    ]


# ============================================================
# 公共分类 API
# ============================================================


@router.get("/categories", response_model=list[dict[str, Any]])
async def get_public_categories(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
    status: str = Query("active"),
):
    """获取指定内容类型的分类列表"""
    ct = (
        await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )
    ).scalar_one_or_none()
    if not ct:
        return []
    result = await db.execute(
        select(models.Category)
        .where(
            models.Category.content_type_id == ct.id,
            models.Category.status == status,
            models.Category.deleted_at.is_(None),
        )
        .order_by(models.Category.sort)
    )
    return [
        {
            "id": c.id,
            "name": c.name,
            "slug": c.slug,
            "icon": c.icon,
            "color": c.color,
            "parent_id": c.parent_id,
            "sort": c.sort,
        }
        for c in result.scalars().all()
    ]


@router.get("/categories/tree", response_model=list[dict[str, Any]])
async def get_public_category_tree(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
    status: str = Query("active"),
):
    """获取分类树"""
    ct = (
        await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )
    ).scalar_one_or_none()
    if not ct:
        return []
    result = await db.execute(
        select(models.Category)
        .where(
            models.Category.content_type_id == ct.id,
            models.Category.status == status,
            models.Category.deleted_at.is_(None),
        )
        .order_by(models.Category.sort)
    )
    all_cats = result.scalars().all()

    def build_tree(parent_id=None):
        tree = []
        for c in all_cats:
            if c.parent_id == parent_id:
                node = {
                    "id": c.id,
                    "name": c.name,
                    "slug": c.slug,
                    "icon": c.icon,
                    "color": c.color,
                    "sort": c.sort,
                }
                children = build_tree(c.id)
                if children:
                    node["children"] = children
                tree.append(node)
        return tree

    return build_tree(None)


# ============================================================
# 公共标签 API
# ============================================================


@router.get("/tags", response_model=list[dict[str, Any]])
async def get_public_tags(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
):
    """获取指定内容类型的标签列表"""
    ct = (
        await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )
    ).scalar_one_or_none()
    if not ct:
        return []
    result = await db.execute(
        select(models.Tag).where(models.Tag.content_type_id == ct.id).order_by(models.Tag.name)
    )
    return [
        {"id": t.id, "name": t.name, "slug": t.slug, "color": t.color}
        for t in result.scalars().all()
    ]


# ============================================================
# 公共内容查询 API
# ============================================================


def _product_to_item(p: models.Product) -> dict[str, Any]:
    return {
        "id": p.id,
        "slug": p.slug,
        "title": p.name,
        "content": {
            "tagline": p.tagline,
            "line": p.line,
            "stack": p.stack,
            "desc": p.desc,
            "features": p.features or [],
            "chineseName": p.chinese_name,
        },
        "custom_fields": p.custom_fields or {},
        "status": p.status,
        "published_at": None,
        "sort": p.sort,
        "view_count": 0,
        "is_flagship": p.is_flagship,
        "is_open_source": p.is_open_source,
        "github": p.github_url or None,
        "demo": p.demo_url or None,
        "website": p.website_url or None,
        "license": p.license or None,
    }


def _case_to_item(c: models.Case) -> dict[str, Any]:
    return {
        "id": c.id,
        "slug": c.name,
        "title": c.name,
        "content": {"industry": c.industry, "desc": c.desc, "tag": c.tag, "href": c.href},
        "custom_fields": c.custom_fields or {},
        "status": c.status,
        "published_at": None,
        "sort": c.sort,
        "view_count": 0,
    }


def _news_to_item(n: models.News) -> dict[str, Any]:
    return {
        "id": n.id,
        "slug": n.slug,
        "title": n.title,
        "content": {"excerpt": n.excerpt, "content_md": n.content_md, "cover_image": n.cover_image},
        "custom_fields": n.custom_fields or {},
        "status": n.status,
        "published_at": n.published_at.isoformat() if n.published_at else None,
        "sort": 0,
        "view_count": n.view_count or 0,
    }


@router.get("/site/{content_type_key}", response_model=dict[str, Any])
async def get_public_entries(
    content_type_key: str,
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    lang: str | None = Query(None, description="语言代码（如 en-US），仅对内容引擎类型生效"),
):
    """按内容类型获取公开内容列表（自动路由到对应专用表）"""
    from sqlalchemy import func as sqlfunc

    if content_type_key == "product":
        stmt = (
            select(models.Product)
            .where(models.Product.deleted_at.is_(None), models.Product.status == "published")
            .order_by(models.Product.sort, models.Product.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = [_product_to_item(p) for p in (await db.execute(stmt)).scalars().all()]
        total = (
            await db.execute(
                select(sqlfunc.count())
                .select_from(models.Product)
                .where(models.Product.deleted_at.is_(None), models.Product.status == "published")
            )
        ).scalar() or 0
    elif content_type_key == "case":
        stmt = (
            select(models.Case)
            .where(models.Case.deleted_at.is_(None), models.Case.status == "published")
            .order_by(models.Case.sort, models.Case.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = [_case_to_item(c) for c in (await db.execute(stmt)).scalars().all()]
        total = (
            await db.execute(
                select(sqlfunc.count())
                .select_from(models.Case)
                .where(models.Case.deleted_at.is_(None), models.Case.status == "published")
            )
        ).scalar() or 0
    elif content_type_key == "news":
        stmt = (
            select(models.News)
            .where(models.News.deleted_at.is_(None), models.News.status == "published")
            .order_by(models.News.published_at.desc(), models.News.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = [_news_to_item(n) for n in (await db.execute(stmt)).scalars().all()]
        total = (
            await db.execute(
                select(sqlfunc.count())
                .select_from(models.News)
                .where(models.News.deleted_at.is_(None), models.News.status == "published")
            )
        ).scalar() or 0
    else:
        ct = (
            await db.execute(
                select(models.ContentType).where(models.ContentType.key == content_type_key)
            )
        ).scalar_one_or_none()
        if not ct:
            raise HTTPException(404, f"Content type '{content_type_key}' not found")
        conds = [
            models.Entry.content_type_id == ct.id,
            models.Entry.status == "published",
            models.Entry.deleted_at.is_(None),
        ]
        total = (
            await db.execute(select(sqlfunc.count()).select_from(models.Entry).where(*conds))
        ).scalar() or 0
        stmt = (
            select(models.Entry)
            .where(*conds)
            .order_by(models.Entry.sort, models.Entry.published_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        entries = (await db.execute(stmt)).scalars().all()
        items = [
            {
                "id": e.id,
                "slug": e.slug,
                "title": e.title,
                "content": e.content or {},
                "custom_fields": e.custom_fields or {},
                "seo": e.seo or {},
                "status": e.status,
                "published_at": e.published_at.isoformat() if e.published_at else None,
                "sort": e.sort,
                "view_count": e.view_count,
                "ai_generated": e.ai_origin is not None,
            }
            for e in entries
        ]
        if lang:
            items = [await _apply_entry_translation(db, it, lang) for it in items]
        for it in items:
            it["og"] = _build_og(it)

    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/site/{content_type_key}/{id_or_slug}", response_model=dict[str, Any])
async def get_public_entry_detail(
    content_type_key: str,
    id_or_slug: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    lang: str | None = Query(None, description="语言代码（如 en-US），仅对内容引擎类型生效"),
):
    """获取公开内容详情（自动路由到对应专用表）。响应带 json_ld（GEO）与 ai_generated 标记。"""
    base = str(request.base_url).rstrip("/")
    if content_type_key == "product":
        if id_or_slug.isdigit():
            p = (
                await db.execute(select(models.Product).where(models.Product.id == int(id_or_slug)))
            ).scalar_one_or_none()
        else:
            p = (
                await db.execute(select(models.Product).where(models.Product.slug == id_or_slug))
            ).scalar_one_or_none()
        if not p:
            raise HTTPException(404, "Product not found")

        async def increment_product_view():
            async with AsyncSessionLocal() as session:
                await session.execute(
                    update(models.Product)
                    .where(models.Product.id == p.id)
                    .values(view_count=models.Product.view_count + 1)
                )
                await session.commit()

        background_tasks.add_task(increment_product_view)
        item = _product_to_item(p)
        item["json_ld"] = _build_json_ld(
            item,
            url=f"{base}{await _page_path(db, 'product', p.slug)}" if p.slug else None,
            kind="product",
        )
        return item
    elif content_type_key == "case":
        if id_or_slug.isdigit():
            c = (
                await db.execute(select(models.Case).where(models.Case.id == int(id_or_slug)))
            ).scalar_one_or_none()
        else:
            c = (
                await db.execute(select(models.Case).where(models.Case.name == id_or_slug))
            ).scalar_one_or_none()
        if not c:
            raise HTTPException(404, "Case not found")
        item = _case_to_item(c)
        item["json_ld"] = _build_json_ld(
            item,
            url=f"{base}{await _page_path(db, 'case', c.name)}" if c.name else None,
            kind="article",
        )
        return item
    elif content_type_key == "news":
        if id_or_slug.isdigit():
            n = (
                await db.execute(select(models.News).where(models.News.id == int(id_or_slug)))
            ).scalar_one_or_none()
        else:
            n = (
                await db.execute(select(models.News).where(models.News.slug == id_or_slug))
            ).scalar_one_or_none()
        if not n:
            raise HTTPException(404, "News not found")

        async def increment_news_view():
            async with AsyncSessionLocal() as session:
                await session.execute(
                    update(models.News)
                    .where(models.News.id == n.id)
                    .values(view_count=models.News.view_count + 1)
                )
                await session.commit()

        background_tasks.add_task(increment_news_view)
        item = _news_to_item(n)
        item["json_ld"] = _build_json_ld(
            item,
            url=f"{base}{await _page_path(db, 'news', n.slug)}" if n.slug else None,
            kind="article",
        )
        return item
    else:
        ct = (
            await db.execute(
                select(models.ContentType).where(models.ContentType.key == content_type_key)
            )
        ).scalar_one_or_none()
        if not ct:
            raise HTTPException(404, f"Content type '{content_type_key}' not found")
        conds = [
            models.Entry.content_type_id == ct.id,
            models.Entry.status == "published",
            models.Entry.deleted_at.is_(None),
        ]
        if id_or_slug.isdigit():
            conds.append(models.Entry.id == int(id_or_slug))
        else:
            conds.append(models.Entry.slug == id_or_slug)
        entry = (await db.execute(select(models.Entry).where(*conds))).scalar_one_or_none()
        if not entry:
            raise HTTPException(404, "Entry not found")
        item = {
            "id": entry.id,
            "slug": entry.slug,
            "title": entry.title,
            "content": entry.content or {},
            "custom_fields": entry.custom_fields or {},
            "seo": entry.seo or {},
            "status": entry.status,
            "published_at": entry.published_at.isoformat() if entry.published_at else None,
            "sort": entry.sort,
            "view_count": (entry.view_count or 0) + 1,
            # AI 内容对外标记（P1-6）：合规与信任需要
            "ai_generated": entry.ai_origin is not None,
        }
        item = await _apply_entry_translation(db, item, lang)
        item["og"] = _build_og(item)
        item["json_ld"] = _build_json_ld(
            item,
            url=f"{base}{await _page_path(db, 'article', entry.slug, entry_id=entry.id, site_id=entry.site_id)}" if entry.slug else None,
            kind="article",
        )
        return item


@router.get("/field-definitions", response_model=list[dict[str, Any]])
async def get_public_field_definitions(
    db: AsyncSession = Depends(get_db),
    content_type_key: str = Query(...),
):
    """获取字段定义（供前台渲染动态字段）"""
    ct = (
        await db.execute(
            select(models.ContentType).where(models.ContentType.key == content_type_key)
        )
    ).scalar_one_or_none()
    if not ct:
        return []

    stmt = (
        select(models.FieldDefinition)
        .where(
            models.FieldDefinition.content_type_id == ct.id,
            models.FieldDefinition.status == "active",
        )
        .order_by(models.FieldDefinition.sort)
    )
    result = await db.execute(stmt)
    fields = result.scalars().all()

    items = []
    for fd in fields:
        opts_result = await db.execute(
            select(models.FieldOption)
            .where(models.FieldOption.definition_id == fd.id)
            .order_by(models.FieldOption.sort)
        )
        options = [
            {"value": o.value, "label": o.label, "color": o.color}
            for o in opts_result.scalars().all()
        ]
        items.append(
            {
                "id": fd.id,
                "field_key": fd.field_key,
                "label": fd.label,
                "field_type": fd.field_type,
                "required": fd.required,
                "default_value": fd.default_value,
                "options": fd.options,
                "validation": fd.validation,
                "group_id": fd.group_id,
                "sort": fd.sort,
                "field_options": options,
            }
        )
    return items


# ============================================================
# 现有公开接口（保持兼容）
# ============================================================


@router.get("/site", response_model=dict[str, Any], summary="公开站点数据（公网/官网读取）")
async def get_public_site_data(db: AsyncSession = Depends(get_db)):
    """一次性返回官网需要的全部内容：站点配置 + 产品 + 案例。"""
    cfg_result = await db.execute(select(models.SiteConfig))
    site_config = {s.key: s.value for s in cfg_result.scalars().all()}

    prod_result = await db.execute(
        select(models.Product)
        .where(models.Product.deleted_at.is_(None), models.Product.status == "published")
        .order_by(models.Product.sort, models.Product.id)
    )
    products = [
        {
            "id": p.id,
            "key": p.slug,
            "name": p.name,
            "chineseName": p.chinese_name,
            "tagline": p.tagline,
            "line": p.line,
            "stack": p.stack,
            "desc": p.desc,
            "features": p.features or [],
            "isFlagship": p.is_flagship,
            "isOpenSource": p.is_open_source,
            "github": p.github_url,
            "demo": p.demo_url,
            "website": p.website_url,
            "license": p.license,
            "custom_fields": p.custom_fields or {},
        }
        for p in prod_result.scalars().all()
    ]

    case_result = await db.execute(
        select(models.Case)
        .where(models.Case.deleted_at.is_(None), models.Case.status == "published")
        .order_by(models.Case.sort, models.Case.id)
    )
    cases = [
        {"industry": c.industry, "name": c.name, "desc": c.desc, "tag": c.tag, "href": c.href}
        for c in case_result.scalars().all()
    ]

    return {"site_config": site_config, "products": products, "cases": cases}


@router.get("/products", response_model=list[dict[str, Any]], summary="公开产品列表")
async def get_public_products(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(models.Product)
        .where(models.Product.deleted_at.is_(None), models.Product.status == "published")
        .order_by(models.Product.sort, models.Product.id)
    )
    return [
        {
            "key": p.slug,
            "name": p.name,
            "chineseName": p.chinese_name,
            "tagline": p.tagline,
            "line": p.line,
            "stack": p.stack,
            "desc": p.desc,
            "features": p.features or [],
            "isFlagship": p.is_flagship,
            "isOpenSource": p.is_open_source,
            "github": p.github_url,
            "demo": p.demo_url,
            "website": p.website_url,
            "license": p.license,
            "custom_fields": p.custom_fields or {},
        }
        for p in result.scalars().all()
    ]


@router.get("/cases", response_model=list[dict[str, Any]], summary="公开案例列表")
async def get_public_cases(db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(models.Case)
        .where(models.Case.deleted_at.is_(None), models.Case.status == "published")
        .order_by(models.Case.sort, models.Case.id)
    )
    return [
        {"industry": c.industry, "name": c.name, "desc": c.desc, "tag": c.tag, "href": c.href}
        for c in result.scalars().all()
    ]


@router.get("/news", response_model=list[dict[str, Any]], summary="公开新闻列表")
async def get_public_news(db: AsyncSession = Depends(get_db), limit: int = 20):
    """官网新闻列表数据源。

    内容引擎的 news 类型条目是新闻的**真源**（详情页反解 / canonical / sitemap
    都建立在 Entry 上，见 _load_page_item 的说明），这里必须以 Entry 为主 ——
    只查旧 News 专用表的话，后台发布的新闻列表能看到、点进详情就 404，
    两边数据源不一致。

    旧 News 专用表作为兜底补位（历史上直接写表的数据），slug 与 Entry 重重的跳过。
    """
    items: list[dict[str, Any]] = []

    ct_row = (
        await db.execute(select(models.ContentType).where(models.ContentType.key == "news"))
    ).scalar_one_or_none()
    if ct_row is not None:
        entries = (
            await db.execute(
                select(models.Entry)
                .where(
                    models.Entry.content_type_id == ct_row.id,
                    models.Entry.status == "published",
                    models.Entry.deleted_at.is_(None),
                )
                .order_by(models.Entry.published_at.desc().nullslast(), models.Entry.id.desc())
                .limit(limit)
            )
        ).scalars().all()
        for e in entries:
            content = e.content or {}
            items.append(
                {
                    "id": e.id,
                    "slug": e.slug,
                    "title": e.title,
                    "excerpt": str(content.get("summary") or "")[:500],
                    "cover_image": content.get("cover") if isinstance(content, dict) else None,
                    "published_at": e.published_at.isoformat() if e.published_at else None,
                }
            )

    if len(items) < limit:
        need = limit - len(items)
        rows = (
            await db.execute(
                select(models.News)
                .where(models.News.deleted_at.is_(None), models.News.status == "published")
                .order_by(*order_nulls_last(models.News.published_at), models.News.id.desc())
                .limit(need)
            )
        ).scalars().all()
        seen_slugs = {i["slug"] for i in items if i.get("slug")}
        for n in rows:
            if n.slug in seen_slugs:
                continue
            seen_slugs.add(n.slug)
            items.append(
                {
                    "id": n.id,
                    "slug": n.slug,
                    "title": n.title,
                    "excerpt": n.excerpt,
                    "cover_image": n.cover_image,
                    "published_at": n.published_at.isoformat() if n.published_at else None,
                }
            )
    return items


@router.get("/news/{slug}", response_model=dict[str, Any], summary="公开新闻详情")
async def get_public_news_detail(
    slug: str,
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    # `/news/{slug}` 这个模式被 JSON 接口先占，HTML 页再注册也命中不到
    # （Starlette 按注册顺序，先注册者胜出）。所以 HTML 走带 `.html` 后缀的
    # 同一个模式，在这里分流 —— 不用改前缀，老链接也不会断。
    if slug.endswith(".html"):
        return await _serve_public_page(request, db, slug, kind="news")

    result = await db.execute(
        select(models.News).where(
            models.News.deleted_at.is_(None),
            models.News.slug == slug,
            models.News.status == "published",
        )
    )
    n = result.scalar_one_or_none()
    if not n:
        raise HTTPException(status_code=404, detail="News not found")

    background_tasks.add_task(_increment_news_view_count, n.id)
    view_count = (n.view_count or 0) + 1
    item = {
        "id": n.id,
        "slug": n.slug,
        "title": n.title,
        "excerpt": n.excerpt,
        "content_md": n.content_md,
        "cover_image": n.cover_image,
        "published_at": n.published_at.isoformat() if n.published_at else None,
        "view_count": view_count,
    }
    item["json_ld"] = _build_json_ld(
        item,
        url=f"{str(request.base_url).rstrip('/')}/news/{n.slug}" if n.slug else None,
        kind="article",
    )
    return item


# ============================================================
# 暂存预览（M4·P3 4.4 staging）
# ============================================================


async def _resolve_preview_entry(db: AsyncSession, token: str):
    """解析预览 token → entry；已过期/已发布/不存在返回 None。"""
    from datetime import datetime

    pv = (
        await db.execute(select(models.EntryPreview).where(models.EntryPreview.token == token))
    ).scalar_one_or_none()
    if not pv:
        return None, "预览不存在"
    if pv.expires_at and pv.expires_at < datetime.now(UTC):
        return None, "预览已过期"
    entry = await db.get(models.Entry, pv.entry_id)
    if not entry or entry.deleted_at:
        return None, "内容不存在"
    if entry.status == "published":
        return None, "内容已发布，预览链接失效"
    return entry, None


@router.get("/preview/{token}.json", include_in_schema=False)
async def preview_entry_json(token: str, db: AsyncSession = Depends(get_db)):
    """暂存预览（JSON 数据）。"""
    entry, err = await _resolve_preview_entry(db, token)
    if not entry:
        raise HTTPException(404 if "失效" not in (err or "") else 410, err or "预览不可用")
    item = {
        "id": entry.id,
        "slug": entry.slug,
        "title": entry.title,
        "content": entry.content or {},
        "custom_fields": entry.custom_fields or {},
        "seo": entry.seo or {},
        "status": entry.status,
        "published_at": entry.published_at.isoformat() if entry.published_at else None,
        "sort": entry.sort,
        "view_count": entry.view_count,
    }
    item["og"] = _build_og(item)
    item["preview"] = True
    return item


def _render_preview_html(entry: models.Entry) -> str:
    """把条目渲染成完整 HTML 文档（彩排页，顶部带预览横幅）。"""
    import html as _h

    item = {
        "title": entry.title,
        "slug": entry.slug,
        "content": entry.content or {},
        "custom_fields": entry.custom_fields or {},
        "seo": entry.seo or {},
    }
    og = _build_og(item)
    title = _h.escape(item.get("title") or "")
    content = item.get("content") or {}
    from cenkor_admin.apps.cms.template_context import _body_html

    body_html = _body_html(content)
    desc = _h.escape(str(og.get("og_description") or ""))
    img = og.get("og_image") or ""
    img_meta = f'<meta property="og:image" content="{_h.escape(img)}" />' if img else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>预览 · {title}</title>
<meta property="og:title" content="{title}" />
<meta property="og:description" content="{desc}" />
{img_meta}
<style>
body{{font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;margin:0;color:#1f2937;background:#f3f4f6;line-height:1.75}}
.banner{{background:#6366f1;color:#fff;text-align:center;padding:8px;font-size:13px;position:sticky;top:0;z-index:10}}
.wrap{{max-width:800px;margin:24px auto;background:#fff;border-radius:12px;padding:32px 40px;box-shadow:0 1px 3px rgba(0,0,0,.06)}}
h1{{font-size:28px;margin:0 0 8px}}
.slug{{color:#9ca3af;font-size:13px;margin-bottom:16px}}
img{{max-width:100%;border-radius:8px}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}
th,td{{border:1px solid #d1d5db;padding:6px 10px}}
blockquote{{border-left:3px solid #d1d5db;padding-left:12px;color:#6b7280}}
pre{{background:#1f2937;color:#f9fafb;padding:12px;border-radius:8px;overflow:auto}}
code{{background:#f3f4f6;padding:1px 5px;border-radius:4px}}
</style>
</head>
<body>
<div class="banner">🖥 暂存预览 · 非正式页面（内容为草稿/待审核状态）</div>
<div class="wrap">
<h1>{title}</h1>
<div class="slug">{_h.escape(entry.slug or "")}</div>
<div>{body_html}</div>
</div>
</body>
</html>"""


# ============================================================
# GEO 落地页：服务端渲染的公开内容页
#
# 为什么必须有这几条路由：AI 爬虫（GPTBot / PerplexityBot / ClaudeBot）
# 抓的是 HTML 源码，既不执行 JS，也不会去调 `/api/v1/public/...` 拿 json_ld。
# 官网是纯静态站、没有文章页，`/llms.txt` 里列出去的链接只会回落到首页 ——
# 结构化数据只有写进页面本身才算数。
# ============================================================

_PAGE_CSS = """
*,*::before,*::after{box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;margin:0;color:#1f2937;background:#fff;line-height:1.8;font-size:17px;-webkit-font-smoothing:antialiased}
header{border-bottom:1px solid #e5e7eb;padding:14px 20px;display:flex;align-items:center;gap:12px}
header .brand{color:#111827;text-decoration:none;font-weight:600;font-size:15px;letter-spacing:.3px}
header nav{margin-left:auto;font-size:13px}
header nav a{color:#6b7280;text-decoration:none}
main{max-width:760px;margin:0 auto;padding:36px 20px 64px}
h1{font-size:30px;line-height:1.35;margin:0 0 16px;letter-spacing:-.3px;font-weight:700}
.meta{color:#9ca3af;font-size:13px;display:flex;gap:14px;flex-wrap:wrap;align-items:center;padding-bottom:22px;border-bottom:1px solid #f3f4f6;margin-bottom:30px}
.badge{background:#eef2ff;color:#4f46e5;border-radius:999px;padding:2px 10px;font-size:12px;line-height:1.6}
.body img{max-width:100%;height:auto;border-radius:8px;display:block;margin:22px 0}
.body h2{font-size:22px;margin:36px 0 12px;line-height:1.4}
.body h3{font-size:19px;margin:28px 0 10px;line-height:1.4}
.body p{margin:0 0 18px}
.body a{color:#4f46e5}
.body ul,.body ol{padding-left:24px;margin:0 0 18px}
.body li{margin:6px 0}
.body blockquote{border-left:3px solid #d1d5db;margin:22px 0;padding:2px 0 2px 16px;color:#6b7280}
.body pre{background:#1f2937;color:#f9fafb;padding:14px;border-radius:8px;overflow:auto;font-size:14px;line-height:1.6}
.body code{background:#f3f4f6;padding:2px 6px;border-radius:4px;font-size:.92em}
.body pre code{background:none;padding:0}
.body table{border-collapse:collapse;width:100%;margin:20px 0;font-size:15px}
.body th,.body td{border:1px solid #e5e7eb;padding:8px 12px;text-align:left}
.body th{background:#f9fafb}
.body hr{border:none;border-top:1px solid #e5e7eb;margin:32px 0}
footer{max-width:760px;margin:0 auto;padding:24px 20px 56px;color:#9ca3af;font-size:13px;border-top:1px solid #f3f4f6}
footer a{color:#6b7280;text-decoration:none}
@media(max-width:640px){h1{font-size:24px}body{font-size:16px}main{padding:24px 16px 48px}}
"""


def _page_description(item: dict) -> str:
    """页面摘要：优先 SEO 字段，其次正文首段纯文本。

    `_build_og` 里 description 可能直接取 `content.text`（整段 HTML），
    塞进 meta 会带标签，这里单独算一份干净的。
    """
    seo = item.get("seo") or {}
    content = item.get("content") or {}
    desc = (
        seo.get("seo_description")
        or seo.get("og_description")
        or seo.get("description")
        or content.get("excerpt")
        or content.get("desc")
        or ""
    )
    if not desc:
        desc = _strip_html(str(content.get("text") or content.get("html") or ""), 200)
    return str(desc).strip()[:200]


async def _render_page_html(
    item: dict,
    *,
    base: str,
    canonical: str,
    kind: str = "article",
    site_name: str = "Cenkor",
    site_desc: str = "",
    site_id: int | None = None,
    tpl: str | None = None,
) -> str:
    """把一条公开内容渲染成完整 HTML（含 JSON-LD / OG / 正文）。

    版式本身交给 Jinja2 主题（DB 可覆盖内置），这里只负责把 item 整理成
    模板上下文，并保证 SEO 元信息与旧版硬编码页面完全对齐。
    """
    import json as _json

    content = item.get("content") or {}
    from cenkor_admin.apps.cms.template_context import _body_html

    body_html = _body_html(content)
    body_html, toc = build_toc(body_html)
    # GEO：答案引擎读正文，不读 JSON-LD。问答对必须在页面上可见，
    # 否则结构化数据与可见内容不一致，会被判为无效标记。
    geo_faq_rows = _geo_faq_rows((item.get("seo") or {}).get("geo"))
    if geo_faq_rows:
        body_html += _render_geo_faq(geo_faq_rows)

    raw_title = str(item.get("title") or item.get("name") or "")
    desc = _page_description(item) or site_desc or ""
    full_title = f"{raw_title} · {site_name}"

    pub = item.get("published_at")
    pub_iso, pub_text = None, ""
    if pub:
        if hasattr(pub, "isoformat"):
            pub_iso = pub.isoformat()
            pub_text = pub.strftime("%Y-%m-%d")
        else:
            pub_iso = str(pub)
            pub_text = str(pub)[:10]

    # JSON-LD：字段缺失就省略，不编造
    ld = _build_json_ld(item, url=canonical, kind=kind)
    if ld.get("image"):
        ld["image"] = _abs_url(base, str(ld["image"]))
    if pub_iso:
        ld["datePublished"] = pub_iso
    upd = item.get("updated_at")
    if upd:
        ld["dateModified"] = upd.isoformat() if hasattr(upd, "isoformat") else str(upd)
    ld["publisher"] = {"@type": "Organization", "name": site_name, "url": base}
    ld["mainEntityOfPage"] = {"@type": "WebPage", "@id": canonical}
    # GEO：作者（有条目作者用作者名，否则用站点名兜底）
    author_name = item.get("author")
    if isinstance(author_name, dict):
        author_name = author_name.get("name")
    ld["author"] = {"@type": "Person", "name": str(author_name or site_name)}
    # meta keywords：与 JSON-LD 同源，取 seo.keywords
    seo_meta = item.get("seo") or {}
    kw = seo_meta.get("keywords") or []
    if isinstance(kw, str):
        kw = [k for k in re.split(r"[,，;；]", kw) if k.strip()]
    keywords_text = ", ".join(str(k).strip() for k in kw if str(k).strip())
    # 提前闭合 </script> 会截断页面
    ld_json = _json.dumps(ld, ensure_ascii=False).replace("</", "<\\/")
    # 面包屑：首页 → 栏目（有则加） → 当前页
    crumbs = [{"@type": "ListItem", "position": 1, "name": site_name, "item": f"{base}/"}]
    cat = item.get("category")
    if isinstance(cat, dict) and cat.get("name"):
        crumbs.append({
            "@type": "ListItem", "position": 2, "name": str(cat.get("name")),
            "item": _abs_url(base, str(cat.get("url") or "")),
        })
    crumbs.append({
        "@type": "ListItem", "position": len(crumbs) + 1,
        "name": raw_title, "item": canonical,
    })
    ld_crumb = _json.dumps(
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": crumbs},
        ensure_ascii=False,
    ).replace("</", "<\\/")

    # og:image 兼容 seo.og_image 与正文封面两种来源
    og_image = _abs_url(base, (item.get("seo") or {}).get("og_image") or content.get("cover_image"))
    # og:video：正文里有 <video> 时补上，社交平台才会渲染成可播卡片
    og_video = _first_video_src(item)

    ai_origin = item.get("ai_origin") or ("1" if item.get("ai_generated") else None)

    model = {
        "kind": kind,
        # 栏目级模板覆盖：空 = 按 kind 走 KIND_TEMPLATE 默认（render.py 里回退）
        "tpl": tpl or None,
        "title": raw_title,
        "full_title": full_title,
        "description": desc,
        "canonical": canonical,
        "base": base,
        "site_name": site_name,
        "site_desc": site_desc,
        "og": {
            "type": kind,
            "site_name": site_name,
            "title": raw_title,
            "description": desc,
            "url": canonical,
            "image": og_image,
            "video": og_video,
        },
        "json_ld": ld_json,
        "json_ld_breadcrumb": ld_crumb,
        "keywords": keywords_text,
        "published_at": pub_iso,
        "published_text": pub_text,
        "updated_at": upd.isoformat() if hasattr(upd, "isoformat") else (str(upd) if upd else None),
        "ai_origin": ai_origin,
        "item": {
            **{k: v for k, v in item.items() if k not in ("content", "custom_fields")},
            "title": raw_title,
            "body_html": body_html,
            "toc": toc,
            "cover": og_image,
            "excerpt": desc,
            "tags": item.get("tags") or [],
            "ai_generated": bool(ai_origin),
        },
        "items": [],
        "pagination": None,
    }
    return await render_page(
        model,
        site_id=site_id or item.get("site_id") or 1,
        base=base,
    )


def _render_404_fallback(base: str, site_name: str = "Cenkor") -> str:
    """404 的最后一道兜底：连 404.html 主题都渲染不出来时用。

    正常路径走 _render_404_html()，它会让用户改的 404.html 生效。
    """
    import html as _h

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>内容不存在 · {_h.escape(site_name)}</title>
<meta name="robots" content="noindex">
<style>{_PAGE_CSS}</style>
</head>
<body>
<header><a class="brand" href="{_h.escape(base)}/">{_h.escape(site_name)}</a></header>
<main><h1>内容不存在</h1><p>该页面可能已下线或链接有误。</p>
<p><a href="{_h.escape(base)}/">返回首页</a></p></main>
</body>
</html>"""


async def _render_404_html(base: str, site_name: str = "Cenkor", *, site_id: int = 1) -> str:
    """404 页走主题的 404.html；渲染失败回退硬编码。

    以前这里是写死的 f-string，用户在模板工作台里改 404.html 完全没效果。
    """
    model = {
        "kind": "404",
        "title": "页面不存在",
        "full_title": f"页面不存在 · {site_name}",
        "description": "",
        "canonical": "",
        "base": base,
        "site_name": site_name,
        "site_desc": "",
        "og": {
            "type": "website",
            "site_name": site_name,
            "title": "页面不存在",
            "description": "",
            "url": "",
            "image": "",
            "video": "",
        },
        "json_ld": "",
        "published_at": None,
        "published_text": "",
        "updated_at": None,
        "ai_origin": None,
        "item": None,
        "items": [],
        "pagination": None,
    }
    try:
        return await render_page(model, site_id=site_id, base=base)
    except Exception:  # pragma: no cover - render_page 内部已兜底
        return _render_404_fallback(base, site_name)


async def _site_meta(db: AsyncSession, site_id: int | None = None) -> tuple[str, str]:
    """品牌名与站点简介（标题 / og / llms.txt 共用）。

    必须按 site_id 取站点自己的品牌配置：之前只读全局 SiteConfig，
    所有站点标题都拼成同一个「辰科」，等于没做分站 SEO。
    """
    if site_id is not None:
        site = (
            (await db.execute(select(models.Site).where(models.Site.id == site_id)))
            .scalars()
            .first()
        )
        if site is not None:
            cfg = {**(site.settings or {}), **(site.seo_defaults or {})}
            name = str(cfg.get("brand.name") or site.name or "")
            desc = str(
                cfg.get("brand.description")
                or cfg.get("default_description")
                or cfg.get("description")
                or ""
            )
            if name:
                return name, desc
    rows = (await db.execute(select(models.SiteConfig))).scalars().all()
    cfg = {r.key: r.value for r in rows}
    name = str(cfg.get("brand.name") or "Cenkor")
    desc = str(cfg.get("brand.description") or cfg.get("seo.default_description") or "")
    return name, desc


async def _type_key_map(db: AsyncSession) -> dict[int, str]:
    """content_type_id → key。卡片 URL、sitemap 都要按条目真实类型算路径。"""
    rows = (await db.execute(select(models.ContentType.id, models.ContentType.key))).all()
    return dict(rows)


async def _load_entry_page_item(
    db: AsyncSession, slug: str, kind: str, *, strict: bool = True
) -> dict | None:
    """从内容引擎取详情 item，分类与标签一并带上（模板里要用）。"""
    conds: list[Any] = [
        models.Entry.slug == slug,
        models.Entry.status == "published",
        models.Entry.deleted_at.is_(None),
    ]
    if strict:
        # 类型必须匹配：/news/{slug}.html 不该把一篇文章当成新闻返回
        conds.append(
            models.Entry.content_type_id.in_(
                select(models.ContentType.id).where(models.ContentType.key == kind)
            )
        )
    row = (await db.execute(select(models.Entry).where(*conds))).scalars().first()
    if not row:
        return None

    # 分类与标签：详情页模板要用。内置 detail.html 引了 item.category / item.tags，
    # 缺这两个键时链式 Undefined 会静默渲染成空，分类和标签在线上永远不显示。
    category = None
    if row.category_id:
        cat = (
            (await db.execute(select(models.Category).where(models.Category.id == row.category_id)))
            .scalars()
            .first()
        )
        if cat is not None:
            # 栏目链接也走规则：以前这里硬编码 /category/{slug}/，后台把栏目
            # 规则改成 /{catdir}/ 之后，详情页面包屑里还是旧形态，点过去 404。
            rules = await url_resolver.load_rules(db, row.site_id or 1)
            catdir = await url_resolver.category_chain(db, cat.id, row.site_id or 1)
            category = {
                "id": cat.id,
                "slug": cat.slug,
                "name": cat.name,
                "url": url_resolver.category_url(
                    rules, slug=cat.slug, catdir=catdir, category_id=cat.id
                ),
            }

    tag_names = list(
        (
            await db.execute(
                select(models.Tag.name)
                .join(models.ContentTag, models.ContentTag.tag_id == models.Tag.id)
                .where(models.ContentTag.content_id == row.id)
                .order_by(models.Tag.id.asc())
            )
        )
        .scalars()
        .all()
    )

    return {
        "id": row.id,
        "site_id": row.site_id,
        "slug": row.slug,
        "title": row.title,
        "content": row.content or {},
        "custom_fields": row.custom_fields or {},
        "seo": row.seo or {},
        "status": row.status,
        "published_at": row.published_at,
        "updated_at": row.updated_at,
        "ai_origin": row.ai_origin,
        "ai_generated": row.ai_origin is not None,
        "category": category,
        "category_id": row.category_id,
        # 手填路径：详情页 canonical 和落盘路径都要用它，否则用户钉死的地址
        # 会被规则重新算一遍，等于白填
        "url_path": row.url_path,
        "tags": tag_names,
        # 真实类型：article 走非严格匹配时可能捞到 case/news 的条目，
        # canonical 得按条目自己的类型算，否则同一个内容会有两个地址
        "content_type": (await _type_key_map(db)).get(row.content_type_id) or kind,
    }


async def _load_page_item(db: AsyncSession, slug: str, kind: str) -> dict | None:
    """按类型查出可用于渲染的 item（统一成 `_build_json_ld` 认识的形状）。

    case / news 的真实数据在**内容引擎**里，和 article 共用 `Entry`；传统的
    `Case` / `News` 独立表只作兜底 —— `Case` 表连 slug 列都没有，一直拿中文
    名当 URL，`News` 表干脆是空的（0 行），只查它等于公开页永远 404。
    """
    if kind == "product":
        # 内容引擎优先，Product 表兜底 —— 产品数据历史上是两套并存的：
        #   · Product 表：官网产品页（17 行，`/product/` 列表读的就是它）
        #   · 内容引擎 product 类型条目（AI 生产的方案型内容，slug 是英文）
        # 只查 Product 表，sitemap 里收录的后者会集体 404。两套 slug 目前无重叠，
        # 真撞了也是新数据优先，符合直觉。
        item = await _load_entry_page_item(db, slug, "product")
        if item is not None:
            return item
        row = (
            await db.execute(
                select(models.Product).where(
                    models.Product.slug == slug,
                    models.Product.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            item = _product_to_item(row)
            item["site_id"] = getattr(row, "site_id", None)
            item["content_type"] = "product"
            return item
        # 两套来源都没有：再不限类型找一次。
        #
        # 这一步不能省。slug 是内容自己起的，不受类型约束 —— 有条 news 类型
        # 的内容 slug 叫 "product-update-batch-review"，从 `/product/{slug}`
        # 进来时严格类型匹配必然落空，直接 404 就再也走不到 canonical 自愈，
        # 用户永远拿不到「该跳到 /news/...」的提示。
        return await _load_entry_page_item(db, slug, "article", strict=False)

    if kind in ("case", "news"):
        item = await _load_entry_page_item(db, slug, kind)
        if item is not None:
            return item
        # 兜底：还没迁到内容引擎的老数据
        if kind == "news":
            row = (
                await db.execute(
                    select(models.News).where(
                        models.News.slug == slug,
                        models.News.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if row is not None:
                item = _news_to_item(row)
                # _news_to_item 把 published_at 转成了 isoformat 字符串（列表 JSON 用），
                # 但页面渲染链（canonical 计算 _page_path → published.year）需要 datetime，
                # 字符串传进去直接 AttributeError 500。兜底路径恢复成原始类型。
                item["published_at"] = row.published_at
            else:
                return await _load_entry_page_item(db, slug, "article", strict=False)
        else:
            row = (
                await db.execute(
                    select(models.Case).where(
                        models.Case.name == slug,
                        models.Case.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if row is not None:
                item = _case_to_item(row)
            else:
                return await _load_entry_page_item(db, slug, "article", strict=False)
        item["site_id"] = getattr(row, "site_id", None)
        item["content_type"] = kind
        return item

    if kind == "page":
        # 单页严格匹配：`/p/about.html` 把一篇文章当单页渲染，面包屑和
        # canonical 会一起指错栏目，而且这种错很难从页面上看出来
        return await _load_entry_page_item(db, slug, "page", strict=True)

    # article：非严格匹配。历史链接（含 sitemap 里已发出的 /article/{slug}.html）
    # 覆盖所有内容类型，按类型硬过滤会让这些地址集体变 404；canonical 会按
    # item["content_type"] 自愈到正确路径。
    return await _load_entry_page_item(db, slug, "article", strict=False)


async def _page_path(
    db: AsyncSession,
    kind: str,
    slug: str | None,
    *,
    site_id: int = 1,
    catdir: str | None = None,
    category_id: int | None = None,
    entry_id: int | None = None,
    published: datetime | None = None,
    url_path: str | None = None,
) -> str:
    """公开页面路径 —— llms.txt / sitemap / JSON-LD / 模板共用的唯一入口。

    改造前这里是 `/{prefix}/{slug}.html` 硬编码，和 `TemplateContext.url()`
    各写一套。两份实现一旦分叉，页面上点着都对、爬虫看到的 canonical 全错，
    只能靠比对页面源码才发现 —— 所以统一收敛到 url_resolver。

    单页（page 类型，如「关于我们」）的默认规则是 `/p/{slug}.html`：这类页面
    和文章共用 `/article/` 会让面包屑和 canonical 都指向错的栏目。
    """
    if not slug:
        return ""
    rules = await url_resolver.load_rules(db, site_id)
    return url_resolver.detail_url(
        rules,
        kind,
        slug=slug,
        entry_id=entry_id,
        catdir=catdir,
        category_id=category_id,
        published=published,
        url_path=url_path,
    )


async def _list_base_path(
    db: AsyncSession,
    site_id: int,
    kind: str,
    *,
    category_slug: str | None = None,
    tag_slug: str | None = None,
) -> str:
    """列表页基路径（不含页码）。分页页在它后面接 `page/{n}/`。

    走规则体系，不再写死 `/category/{slug}/`、`/tag/{slug}/`、`/{kind}/`：
    用户在后台把栏目规则改成 `{catdir}/` 之后，栏目页地址必须跟着变，
    否则页内链接和 canonical 全指向旧地址 —— 页面上看着正常，爬虫看到的是错的。
    """
    rules = await url_resolver.load_rules(db, site_id)
    if category_slug:
        cat = await _category_by_slug(db, site_id, category_slug)
        if cat is not None:
            catdir = await url_resolver.category_chain(db, cat.id, site_id)
            return url_resolver.category_base(
                rules,
                slug=category_slug,
                catdir=catdir,
                category_id=cat.id,
                type_key=kind,
            )
        return f"/category/{category_slug}/"
    if tag_slug:
        tag = await _tag_by_slug(db, site_id, tag_slug)
        if tag is not None:
            return url_resolver.tag_base(
                rules, slug=tag_slug, tag_id=tag.id, type_key=kind
            )
        return f"/tag/{tag_slug}/"
    return url_resolver.list_base(rules, kind)


async def _category_by_slug(
    db: AsyncSession, site_id: int, slug: str
) -> models.Category | None:
    return (
        (
            await db.execute(
                select(models.Category).where(
                    models.Category.site_id == site_id,
                    models.Category.slug == slug,
                    models.Category.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .first()
    )


async def _tag_by_slug(db: AsyncSession, site_id: int, slug: str) -> models.Tag | None:
    return (
        (
            await db.execute(
                select(models.Tag).where(
                    models.Tag.site_id == site_id,
                    models.Tag.slug == slug,
                )
            )
        )
        .scalars()
        .first()
    )


def _search_pagination(pg: dict, *, base: str, kw: str) -> dict:
    """搜索结果翻页必须带着关键词，塞不进路径，只能留在 query 上。"""
    q = f"kw={quote(kw)}"

    def u(n: int) -> str:
        return f"{base}/search/?{q}" + (f"&page={n}" if n > 1 else "")

    pg["url"] = u(pg["page"])
    pg["first_url"] = u(1)
    pg["last_url"] = u(pg["total_pages"])
    pg["prev_url"] = u(pg["page"] - 1) if pg["has_prev"] else None
    pg["next_url"] = u(pg["page"] + 1) if pg["has_next"] else None
    pg["pages"] = [{"n": n, "url": u(n), "current": n == pg["page"]} for n in pg["window"]]
    return pg


# ============================================================
# 列表页（主题 list.html）
# ============================================================

# kind -> (标题, 默认描述)
_LIST_META = {
    "article": ("文章", "全部已发布的文章与动态"),
    "product": ("产品", "可私有化部署的企业级软件产品"),
    "news": ("新闻", "公司新闻与行业动态"),
    "case": ("案例", "客户实践与落地案例"),
}

LIST_PER_PAGE = 12


def request_host(request: Request) -> str:
    """请求 Host（去端口、转小写）。站点解析与静态缓存共用同一口径。

    IPv6 字面量形如 `[::1]:8002`，按冒号切会切碎，单独处理。
    """
    raw = (request.headers.get("host") or "").strip()
    if raw.startswith("["):
        return raw[1 : raw.find("]")].lower() if "]" in raw else raw.lower()
    return raw.split(":")[0].strip().lower()


async def _resolve_site(db: AsyncSession, request: Request) -> tuple[int, str, str]:
    """按 Host 解析当前站点，解析不到就用第一个站点。

    品牌名仍读 SiteConfig（与详情页 _site_meta 保持同一口径），
    站点 id 单独查 Site 表 —— 列表页要按 site_id 过滤条目。
    """
    host = request_host(request)
    row = None
    if host:
        row = (
            (await db.execute(select(models.Site).where(func.lower(models.Site.domain) == host)))
            .scalars()
            .first()
        )
    if row is None:
        row = (
            (await db.execute(select(models.Site).order_by(models.Site.id.asc()))).scalars().first()
        )
    site_id = row.id if row is not None else 1
    name, desc = await _site_meta(db, site_id)
    return site_id, name, desc


def _entry_excerpt(content: dict, seo: dict, limit: int = 160) -> str:
    return str(
        seo.get("description")
        or _strip_html(str(content.get("text") or content.get("html") or ""), limit)
    ).strip()


async def _entry_cards(
    db: AsyncSession, entries: list, base: str, type_keys: dict[int, str] | None = None
) -> list[dict[str, Any]]:
    """条目 → 模板卡片。字段与 TemplateContext._entry_card 对齐。

    分类和标签是**批量**查的：列表 12 条不能退化成 24 次 SQL。
    卡片链接按条目自己的内容类型拼：/case/ 列表里的卡片不能再指向 /article/，
    否则点进去虽然能开，但地址是错的（canonical 全靠 301 自愈不现实）。
    """
    if not entries:
        return []
    keys = type_keys if type_keys is not None else await _type_key_map(db)
    # 多站点：规则按站点隔离，卡片链接必须用条目自己的 site_id 算，
    # 否则 man.cenkor.site 的栏目卡片会按站点 1 的默认规则生成 /news/... 旧地址。
    card_site_id = getattr(entries[0], "site_id", None) or 1
    ids = [e.id for e in entries]

    cat_ids = {e.category_id for e in entries if e.category_id}
    cats: dict[int, Any] = {}
    if cat_ids:
        rows = (
            (await db.execute(select(models.Category).where(models.Category.id.in_(cat_ids))))
            .scalars()
            .all()
        )
        cats = {c.id: c for c in rows}

    tag_map: dict[int, list[str]] = {}
    rows = (
        await db.execute(
            select(models.ContentTag.content_id, models.Tag.name)
            .join(models.Tag, models.Tag.id == models.ContentTag.tag_id)
            .where(models.ContentTag.content_id.in_(ids))
            .order_by(models.Tag.id.asc())
        )
    ).all()
    for cid, name in rows:
        tag_map.setdefault(cid, []).append(name)

    # 栏目目录链：规则用到 {catdir} 时卡片链接才拼得对。一次查完，几十条而已。
    chains = await url_resolver.category_chains(db, card_site_id)
    rules = await url_resolver.load_rules(db, card_site_id)

    out: list[dict[str, Any]] = []
    for e in entries:
        content = dict(e.content or {})
        seo = dict(e.seo or {})
        cat = cats.get(e.category_id)
        ct_key = keys.get(e.content_type_id) or "article"
        out.append(
            {
                "id": e.id,
                "type": ct_key,
                "slug": e.slug,
                "title": e.title,
                "excerpt": _entry_excerpt(content, seo),
                "cover": content.get("cover_image") or seo.get("og_image"),
                "url": f"{base}{await _page_path(db, ct_key, e.slug, catdir=chains.get(e.category_id) if e.category_id else None, category_id=e.category_id, published=e.published_at, url_path=e.url_path, entry_id=e.id, site_id=card_site_id)}",
                "published_at": e.published_at.isoformat() if e.published_at else None,
                "updated_at": e.updated_at.isoformat() if e.updated_at else None,
                "view_count": e.view_count or 0,
                "sort": e.sort or 0,
                "ai_generated": e.ai_origin is not None,
                "content": content,
                "custom_fields": dict(e.custom_fields or {}),
                "seo": seo,
                "category": (
                    {
                        "id": cat.id,
                        "slug": cat.slug,
                        "name": cat.name,
                        "url": f"{base}"
                        + url_resolver.category_url(
                            rules,
                            slug=cat.slug,
                            catdir=chains.get(cat.id),
                            category_id=cat.id,
                        ),
                    }
                    if cat is not None
                    else None
                ),
                "tags": tag_map.get(e.id, []),
            }
        )
    return out


def _list_model(
    *,
    base: str,
    site_name: str,
    site_desc: str,
    title: str,
    description: str,
    canonical: str,
    items: list[dict[str, Any]],
    pagination: dict[str, Any],
    tpl: str | None = None,
    keywords: str = "",
    seo_title: str = "",
) -> dict[str, Any]:
    """列表页的 page 对象。字段与详情页保持同构，模板不用为列表页写第二套。"""
    import json as _json

    og_title = seo_title or title
    ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage" if seo_title else "WebSite",
        "name": og_title,
        "description": description or site_desc,
        "url": canonical,
        "inLanguage": "zh-CN",
        "isPartOf": {"@type": "WebSite", "name": site_name, "url": f"{base}/"},
    }
    ld_json = _json.dumps(ld, ensure_ascii=False).replace("</", "<\\/")
    crumb = _json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": site_name, "item": f"{base}/"},
                {"@type": "ListItem", "position": 2, "name": og_title, "item": canonical},
            ],
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")
    return {
        "kind": "list",
        # 栏目级模板覆盖：render.py 里空值回退 KIND_TEMPLATE 默认
        "tpl": tpl or None,
        "title": title,
        "full_title": f"{og_title} · {site_name}",
        "description": description or site_desc,
        "canonical": canonical,
        "base": base,
        "site_name": site_name,
        "site_desc": site_desc,
        "keywords": keywords,
        "json_ld": ld_json,
        "json_ld_breadcrumb": crumb,
        "og": {
            "type": "website",
            "site_name": site_name,
            "title": og_title,
            "description": description or site_desc,
            "url": canonical,
            "image": "",
            "video": "",
        },
        "published_at": None,
        "published_text": "",
        "updated_at": None,
        "ai_origin": None,
        "item": None,
        "items": items,
        "pagination": pagination,
    }


async def _product_cards(db: AsyncSession, rows: list, base: str) -> list[dict[str, Any]]:
    """Product 表 → 模板卡片。

    注意：`/product/{slug}.html` 详情查的是 **Product 表**，不是
    `ContentType(key='product')` 的条目 —— 项目里这两套是并存的（产品目录 17 行
    vs 产品类型条目 5 条）。列表必须跟详情同源，否则点进去就 404。
    """
    out: list[dict[str, Any]] = []
    for p in rows:
        out.append(
            {
                "id": p.id,
                "type": "product",
                "slug": p.slug,
                "title": p.name,
                "excerpt": _strip_html(str(p.tagline or p.desc or ""), 160),
                "cover": None,
                "url": f"{base}{await _page_path(db, 'product', p.slug)}",
                "published_at": None,
                "updated_at": None,
                "view_count": 0,
                "sort": p.sort or 0,
                "ai_generated": False,
                "content": {
                    "tagline": p.tagline,
                    "line": p.line,
                    "stack": p.stack,
                    "desc": p.desc,
                    "features": p.features or [],
                    "chinese_name": p.chinese_name,
                },
                "custom_fields": dict(p.custom_fields or {}),
                "seo": {},
                "category": None,
                "tags": [],
                "is_flagship": p.is_flagship,
                "is_open_source": p.is_open_source,
                "github": p.github_url,
                "demo": p.demo_url,
                "website": p.website_url,
                "license": p.license,
            }
        )
    return out


async def _html_404(request: Request, db: AsyncSession) -> Response:
    """统一 404：走主题的 404.html，别让未知路径掉进静态兜底变成 200 首页。"""
    base = str(request.base_url).rstrip("/")
    site_id, site_name, _ = await _resolve_site(db, request)
    return csp.html_response(
        await _render_404_html(base, site_name, site_id=site_id),
        status_code=404,
    )


async def _serve_product_list(
    db: AsyncSession,
    *,
    request: Request,
    site_id: int,
    base: str,
    page: int,
    site_name: str,
    site_desc: str,
    from_query: bool = False,
) -> Response:
    """产品列表：直接查 Product 表，与 /product/{slug}.html 详情同源。"""
    conds: list[Any] = [models.Product.deleted_at.is_(None), models.Product.status == "published"]
    if hasattr(models.Product, "site_id"):
        # 历史数据里 site_id 可能是 NULL，不能简单等值过滤，否则整页空
        conds.append(or_(models.Product.site_id == site_id, models.Product.site_id.is_(None)))

    total = (
        await db.execute(select(func.count()).select_from(models.Product).where(*conds))
    ).scalar() or 0
    base_path = await _list_base_path(db, site_id, "product")
    pg = build_pagination(page, total, LIST_PER_PAGE, 5, base_path=base_path)

    # 规范地址自愈：产品列表页也走规则体系，老地址 301 到新地址
    expected = url_resolver.permalink_page(base_path, page)
    origin = _origin_path(request)
    if origin and origin != expected:
        return RedirectResponse(f"{base}{expected}", status_code=301)

    # 老的 ?page=N 与越界页码统一 301 到规范地址，别让爬虫把同一页收成两个 URL
    if (from_query and pg["page"] > 1) or page != pg["page"]:
        return RedirectResponse(f"{base}{page_url(base_path, pg['page'])}", status_code=301)
    absolutize_pagination(pg, base)

    rows = (
        (
            await db.execute(
                select(models.Product)
                .where(*conds)
                .order_by(models.Product.sort.asc(), models.Product.id.asc())
                .offset((pg["page"] - 1) * LIST_PER_PAGE)
                .limit(LIST_PER_PAGE)
            )
        )
        .scalars()
        .all()
    )

    title, description = _LIST_META["product"]
    model = _list_model(
        base=base,
        site_name=site_name,
        site_desc=site_desc,
        title=title,
        description=description,
        canonical=f"{base}{page_url(base_path, pg['page'])}",
        items=await _product_cards(db, rows, base),
        pagination=pg,
    )
    return csp.html_response(
        await render_page(model, site_id=site_id, base=base),
        # 页面 HTML 不缓存：切换主题/模板后必须立即可见
        headers={"Cache-Control": "no-cache"},
    )


async def _category_template(db: AsyncSession, category_id: Any) -> str | None:
    """栏目配置的主题内模板文件名（如 list.html），未配或栏目不存在返回 None。"""
    if not category_id:
        return None
    try:
        return (
            await db.execute(
                select(models.Category.template).where(
                    models.Category.id == int(category_id)
                )
            )
        ).scalar_one_or_none()
    except Exception:
        return None


async def _serve_list_page(
    request: Request,
    db: AsyncSession,
    *,
    kind: str = "article",
    page: int = 1,
    category_slug: str | None = None,
    tag_slug: str | None = None,
    kw: str | None = None,
    from_query: bool = False,
) -> Response:
    """列表页统一入口：文章列表 / 分类 / 标签 / 搜索共用一套查询与分页。

    from_query 标记页码是 `?page=N` 这种老式传参。老地址一律 301 到
    `/…/page/N/`，否则同一页会有两个可访问 URL，且 query 版本永远进不了静态缓存。
    """
    base = str(request.base_url).rstrip("/")
    site_id, site_name, site_desc = await _resolve_site(db, request)

    # 产品走 Product 表（与 /product/{slug}.html 同源），其余走内容引擎条目
    if kind == "product":
        return await _serve_product_list(
            db,
            request=request,
            site_id=site_id,
            base=base,
            page=page,
            site_name=site_name,
            site_desc=site_desc,
            from_query=from_query,
        )

    async def not_found() -> Response:
        return await _html_404(request, db)

    ct = (
        (await db.execute(select(models.ContentType).where(models.ContentType.key == kind)))
        .scalars()
        .first()
    )
    if ct is None:
        return await not_found()

    # 分类 / 标签各自属于某个内容类型。不能固定用 kind 的类型去过滤：
    # 「产品动态」这个分类挂的是 product 类型，按 article 过滤永远 0 条。
    type_id = ct.id
    extra: list[Any] = []
    title, description = _LIST_META.get(kind, (kind, ""))
    cat_keywords: list[str] = []
    cat_seo_title: str = ""
    # 栏目级模板：这个栏目页用栏目自己配的模板渲染（无栏目/未配则回退默认）
    cat_tpl: str | None = None

    if category_slug:
        cat = (
            (
                await db.execute(
                    select(models.Category).where(
                        models.Category.site_id == site_id,
                        models.Category.slug == category_slug,
                    )
                )
            )
            .scalars()
            .first()
        )
        if cat is None:
            return await not_found()
        type_id = cat.content_type_id or ct.id
        extra.append(models.Entry.category_id == cat.id)
        cat_tpl = cat.template or None
        cseo = cat.seo or {}
        title = cat.name
        description = str(
            cseo.get("description")
            or cat.description
            or f"{cat.name} 分类下的全部内容"
        )
        cat_keywords = cseo.get("keywords") or []
        cat_seo_title = str(cseo.get("title") or cat.name)
    elif tag_slug:
        tag = (
            (
                await db.execute(
                    select(models.Tag).where(
                        models.Tag.site_id == site_id, models.Tag.slug == tag_slug
                    )
                )
            )
            .scalars()
            .first()
        )
        if tag is None:
            return await not_found()
        type_id = tag.content_type_id or ct.id
        extra.append(
            models.Entry.id.in_(
                select(models.ContentTag.content_id)
                .join(models.Tag, models.Tag.id == models.ContentTag.tag_id)
                .where(models.Tag.id == tag.id)
            )
        )
        title = f"标签：{tag.name}"
        description = f"带「{tag.name}」标签的内容"
    elif kw:
        kw = kw.strip()
        if kw:
            like = f"%{kw}%"
            # 标签/关键词也要能命中：详情页和标签云里的 ?kw= 链接
            # 指向的就是这里，只搜标题的话大量标签点进来是空结果。
            extra.append(
                or_(
                    models.Entry.title.ilike(like),
                    models.Entry.slug.ilike(like),
                    cast(models.Entry.content, Text).ilike(like),
                    cast(models.Entry.seo, Text).ilike(like),
                    models.Entry.id.in_(
                        select(models.ContentTag.content_id)
                        .join(models.Tag, models.Tag.id == models.ContentTag.tag_id)
                        .where(models.Tag.name.ilike(like))
                    ),
                )
            )
            title = f"搜索：{kw}"
            description = f"含「{kw}」的内容"

    conds: list[Any] = [
        models.Entry.site_id == site_id,
        models.Entry.status == "published",
        models.Entry.deleted_at.is_(None),
        or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > datetime.now(tz=UTC)),
    ]
    # 搜索跨内容类型：/search/ 默认走 article 类型，但站里大量内容是 news，
    # 按类型过滤会让搜索几乎恒为空。标签/栏目页仍按类型限定。
    if not kw:
        conds.append(models.Entry.content_type_id == type_id)
    conds.extend(extra)

    total = (
        await db.execute(select(func.count()).select_from(models.Entry).where(*conds))
    ).scalar() or 0

    base_path = await _list_base_path(
        db, site_id, kind, category_slug=category_slug, tag_slug=tag_slug
    )

    # 搜索页的筛选条件在 query 上，页码没法塞进路径，保持 `?kw=x&page=n`
    pg = build_pagination(page, total, LIST_PER_PAGE, 5, base_path=None if kw else base_path)

    # 老的 ?page=N、以及越界页码，统一 301 到规范地址。
    # 不跳的话同一页会有两个可访问 URL，canonical 也说不清哪个是真的。
    if not kw and ((from_query and pg["page"] > 1) or page != pg["page"]):
        return RedirectResponse(f"{base}{page_url(base_path, pg['page'])}", status_code=301)

    # 规范地址自愈：当前请求路径跟规则算出来的规范地址不一致 → 301。
    # 用户改了列表页/栏目页规则之后，老地址（/article/、/category/xx/）
    # 必须跳到新地址，否则同一份内容有两个可访问 URL，权重被稀释。
    #
    # canonical 也必须等于规范地址：写死 `/category/{slug}/`、`/{kind}/` 的话，
    # 用户改完规则页面照常打开，但 canonical 还指着旧地址 ——
    # 页面上看着正常，爬虫拿到的是「这个页面在别处还有一份」。
    if kw:
        canonical = f"{base}/search/?kw={kw}"
        expected = ""
    else:
        expected = url_resolver.permalink_page(base_path, pg["page"])
        canonical = f"{base}{expected}"
        origin = _origin_path(request)
        if origin and origin != expected:
            return RedirectResponse(f"{base}{expected}", status_code=301)

    if kw:
        pg = _search_pagination(pg, base=base, kw=kw)
        canonical = pg["url"]
    else:
        absolutize_pagination(pg, base)
        canonical = pg["url"]

    rows = (
        (
            await db.execute(
                select(models.Entry)
                .where(*conds)
                .order_by(
                    models.Entry.sort.asc(),
                    models.Entry.published_at.desc().nullslast(),
                    models.Entry.id.desc(),
                )
                .offset((pg["page"] - 1) * LIST_PER_PAGE)
                .limit(LIST_PER_PAGE)
            )
        )
        .scalars()
        .all()
    )

    items = await _entry_cards(db, rows, base, await _type_key_map(db))
    model = _list_model(
        base=base,
        site_name=site_name,
        site_desc=site_desc,
        title=title,
        description=description,
        canonical=canonical,
        items=items,
        pagination=pg,
        tpl=cat_tpl,
        keywords=", ".join(str(k) for k in cat_keywords if str(k).strip()),
        seo_title=cat_seo_title,
    )
    headers = {"Cache-Control": "no-cache"}
    if kw:
        # 搜索结果页是无限薄内容，被收录只会稀释站点权重
        headers["X-Robots-Tag"] = "noindex, follow"
    return csp.html_response(
        await render_page(model, site_id=site_id, base=base),
        headers=headers,
    )


async def render_home(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """站点首页（走主题 list.html，``is_home`` 由 canonical="/" 判定）。

    与列表页的区别只有三点：
    - canonical 固定为 "/"，render.py 据此把 ``is_home`` 置为真，主题才会出 Hero；
    - 不参与分页跳转，固定取当前站点最新发布的若干条；
    - 内容跨内容类型，首页展示全站最新动态，而不是只看 article。

    站点由 Host 解析（``_resolve_site``），ORM 层已按当前站点自动过滤，
    所以每个站点拿到的都是自己的内容。
    """
    base = str(request.base_url).rstrip("/")
    site_id, site_name, site_desc = await _resolve_site(db, request)

    conds: list[Any] = [
        models.Entry.site_id == site_id,
        models.Entry.status == "published",
        models.Entry.deleted_at.is_(None),
        or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > datetime.now(tz=UTC)),
    ]
    rows = (
        (
            await db.execute(
                select(models.Entry)
                .where(*conds)
                .order_by(
                    models.Entry.sort.asc(),
                    models.Entry.published_at.desc().nullslast(),
                    models.Entry.id.desc(),
                )
                .limit(LIST_PER_PAGE)
            )
        )
        .scalars()
        .all()
    )

    items = await _entry_cards(db, rows, base, await _type_key_map(db))
    # 首页只展示一屏，不生成翻页链接：总条数就等于本屏条数，pagination 恒为 1 页。
    pg = build_pagination(1, len(items), LIST_PER_PAGE, 5, base_path=None)
    model = _list_model(
        base=base,
        site_name=site_name,
        site_desc=site_desc,
        title=site_name,
        description=site_desc,
        canonical=f"{base}/",
        items=items,
        pagination=pg,
    )
    # kind 改成 home：landing / corporate 主题靠它避免在 Hero 下面再重复一个列表标题；
    # full_title 直接用站点名，否则默认会拼成「辰科 · 辰科」。
    model["kind"] = "home"
    model["full_title"] = site_name
    import json as _json
    model["json_ld"] = _json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": site_name,
            "url": f"{base}/",
            "description": site_desc,
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")
    blocks = await home_blocks.load(db, site_id)
    if blocks:
        model["home_blocks_html"] = builder_renderer.render_blocks(
            blocks, {"site_name": site_name}
        )
        model["home_blocks_css"] = builder_renderer.blocks_css()
    return csp.html_response(
        await render_page(model, site_id=site_id, base=base),
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/article/", include_in_schema=False)
async def article_index(
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """文章列表页（走主题 list.html）。`?page=N` 会被 301 到 `/article/page/N/`。"""
    return await _serve_list_page(
        request, db, kind="article", page=page, from_query="page" in request.query_params
    )


@router.get("/product/", include_in_schema=False)
async def product_index(
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """产品列表页。"""
    return await _serve_list_page(
        request, db, kind="product", page=page, from_query="page" in request.query_params
    )


@router.get("/case/", include_in_schema=False)
async def case_index(
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """案例列表页（走主题 list.html）。"""
    return await _serve_list_page(
        request, db, kind="case", page=page, from_query="page" in request.query_params
    )


@router.get("/news/", include_in_schema=False)
async def news_index(
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """新闻列表页。注意 `/news` 那几条是 JSON 接口，和带斜杠的两套。"""
    return await _serve_list_page(
        request, db, kind="news", page=page, from_query="page" in request.query_params
    )


@router.get("/category/{slug}/", include_in_schema=False)
async def category_page(
    slug: str,
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """分类列表页。"""
    return await _serve_list_page(
        request,
        db,
        kind="article",
        page=page,
        category_slug=slug,
        from_query="page" in request.query_params,
    )


@router.get("/tag/{slug}/", include_in_schema=False)
async def tag_page(
    slug: str,
    request: Request,
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """标签列表页。"""
    return await _serve_list_page(
        request,
        db,
        kind="article",
        page=page,
        tag_slug=slug,
        from_query="page" in request.query_params,
    )


@router.get("/{kind}/page/{n}/", include_in_schema=False)
async def kind_paged(
    kind: str,
    n: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """列表分页页：`/article/page/2/`。

    泛型路由必须严格限定在已知列表类型上，否则 `/foo/page/1/` 会拿一个空列表
    冒充有效页面，被爬虫收进去就是无穷薄内容。

    页码收成 str 再手工解析：写成 `n: int` 时非数字页码会被 FastAPI 判 422，
    而 nginx 侧又只转发数字，非法页码会掉进静态兜底返回 200 首页 —— 假 200
    是这个项目已经踩过一次的坑，宁可显式 404。
    """
    if kind not in _LIST_META:
        # 自定义栏目基路径（如 /mes-selection/）也会被这条泛型路由吃掉：
        # /mes-selection/page/2/ 的 kind 不是已知列表类型，但它是栏目分页。
        # 交回兜底解析器按栏目规则反解，而不是直接 404。
        return await resolve_custom_path(request, f"{kind}/page/{n}/", db)
    try:
        page_no = int(str(n).strip())
    except (TypeError, ValueError):
        return await _html_404(request, db)
    if page_no <= 1:
        # `/article/page/1/` 和 `/article/` 是同一份内容，留两个地址就是给自己
        # 制造重复页面。第 1 页统一回基路径。
        site_id, _, _ = await _resolve_site(db, request)
        base_path = await _list_base_path(db, site_id, kind)
        # 相对路径重定向（CodeQL py/url-redirection）：不拼 request.base_url ——
        # 它来自可伪造的 Host 头；相对地址由浏览器在当前源内解析，天然没有开放重定向。
        return RedirectResponse(base_path, status_code=301)
    return await _serve_list_page(request, db, kind=kind, page=page_no)


@router.get("/category/{slug}/page/{n}/", include_in_schema=False)
async def category_paged(
    slug: str,
    n: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """分类分页页：`/category/{slug}/page/2/`。"""
    try:
        page_no = int(str(n).strip())
    except (TypeError, ValueError):
        return await _html_404(request, db)
    if page_no <= 1:
        site_id, _, _ = await _resolve_site(db, request)
        base_path = await _list_base_path(db, site_id, "article", category_slug=slug)
        # 相对路径重定向，理由同 list_paged（不拼可伪造的 Host 头）。
        return RedirectResponse(base_path, status_code=301)
    return await _serve_list_page(request, db, kind="article", page=page_no, category_slug=slug)


@router.get("/tag/{slug}/page/{n}/", include_in_schema=False)
async def tag_paged(
    slug: str,
    n: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """标签分页页：`/tag/{slug}/page/2/`。"""
    try:
        page_no = int(str(n).strip())
    except (TypeError, ValueError):
        return await _html_404(request, db)
    if page_no <= 1:
        site_id, _, _ = await _resolve_site(db, request)
        base_path = await _list_base_path(db, site_id, "article", tag_slug=slug)
        # 相对路径重定向，理由同 list_paged（不拼可伪造的 Host 头）。
        return RedirectResponse(base_path, status_code=301)
    return await _serve_list_page(request, db, kind="article", page=page_no, tag_slug=slug)


@router.get("/search/", include_in_schema=False)
async def search_page(
    request: Request,
    kw: str = Query("", description="关键词"),
    page: int = Query(1),
    db: AsyncSession = Depends(get_db),
):
    """搜索页（HTML）。JSON 版仍是 /api/v1/public/search，两者互不影响。"""
    kw = kw.strip()
    if not kw:
        # 空搜索页就是 /article/ 的副本，留着只会让爬虫收到两份一样的内容
        return RedirectResponse("/article/", status_code=302)
    return await _serve_list_page(request, db, kind="article", page=page, kw=kw)


async def _serve_public_page(
    request: Request, db: AsyncSession, raw_slug: str, *, kind: str
) -> Response:
    base = str(request.base_url).rstrip("/")
    slug = raw_slug[:-5] if raw_slug.endswith(".html") else raw_slug
    _sid, site_name, site_desc = await _resolve_site(db, request)
    item = await _load_page_item(db, slug, kind)
    if not item:
        return await _html_404(request, db)

    # P2-3 页面级 A/B：同一个 URL 按 cookie 分流两份内容。
    # 分流页不能落静态缓存 —— 落下去就把某一份版本钉死成全站默认了。
    ab_test, ab_variant = await ab_service.assign(
        db, item["id"], request.cookies.get(ab_service.cookie_name(item["id"]))
    )
    if ab_test is not None:
        item = ab_service.apply(item, ab_test, ab_variant)
    # 栏目链一次算好，canonical 和落盘路径共用：两处各算一次的话，
    # 规则一变就可能出现「页面 canonical 是 A、静态文件在 B」的对不上。
    catdir = await url_resolver.category_chain(db, item.get("category_id"), _sid)
    page_path = await _page_path(
        db,
        item.get("content_type") or kind,
        slug,
        site_id=_sid,
        catdir=catdir,
        category_id=item.get("category_id"),
        entry_id=item.get("id"),
        published=item.get("published_at"),
        url_path=item.get("url_path"),
    )
    canonical = f"{base}{page_path}"
    kind = item.get("content_type") or kind
    # 栏目级模板：该条目所属栏目配了 template 就用它渲染详情页
    cat_tpl = await _category_template(db, item.get("category_id"))

    # 规范地址自愈：page_path 就是这条内容在**当前规则**下的规范地址。
    # 请求路径跟它不一致就 301 —— 规则改过之后老地址（/article/x.html）
    # 必须跳到新地址，否则同一份内容会有两个可访问 URL，爬虫收录哪个全看运气。
    #
    # 这也顺带纠正了「类型猜错」：page_path 用条目真实 content_type 算的，
    # 所以 /article/ 开头但实际是 product 的条目会被纠正到 /product/ 下。
    origin = _origin_path(request)
    if page_path and origin != page_path:
        return RedirectResponse(canonical, status_code=301)

    html = await _render_page_html(
        item,
        base=base,
        canonical=canonical,
        kind=kind,
        site_name=site_name,
        site_desc=site_desc,
        site_id=item.get("site_id"),
        tpl=cat_tpl,
    )
    # P2：渲染成功就地落盘，nginx 下次直接出文件，不再进 Python。
    # 只在「请求 Host == 站点规范域名」时写，否则会把错误 canonical 写进静态文件。
    if ab_test is None:
        await static_cache.record_public_page(
            db,
            site_id=item.get("site_id") or 1,
            host=request_host(request),
            url_path=page_path,
            html=html,
        )
    resp = csp.html_response(
        html,
        # 详情页不缓存：切换主题/模板后必须立即可见
        headers={"Cache-Control": "no-cache"},
    )
    if ab_test is not None:
        resp.set_cookie(
            ab_service.cookie_name(item["id"]),
            ab_variant,
            max_age=ab_service.COOKIE_MAX_AGE,
            path="/",
            samesite="lax",
        )
        # 同一 URL 有两种内容，中间任何一层缓存都会让一部分人永远只看到 A
        resp.headers["Cache-Control"] = "private, no-store"
    return resp


@router.get("/article/{slug}", include_in_schema=False)
async def article_page(slug: str, request: Request, db: AsyncSession = Depends(get_db)):
    """条目的公开 HTML 页（GEO 落地页）。"""
    return await _serve_public_page(request, db, slug, kind="article")


@router.get("/product/{slug}", include_in_schema=False)
async def product_page(slug: str, request: Request, db: AsyncSession = Depends(get_db)):
    return await _serve_public_page(request, db, slug, kind="product")


# 注意：这里**没有** `/news/{slug}` 的 HTML 路由。
# 该路径已被既有的新闻详情 JSON 接口占用（见文件上方 `get_public_news_detail`），
# 同一路径重复注册时先注册者胜出，后加的那个永远不会命中 —— 与其留一个
# 看着存在实则不可达的路由，不如不定义。新闻如需公开页，另起前缀。


@router.get("/case/{slug}", include_in_schema=False)
async def case_page(slug: str, request: Request, db: AsyncSession = Depends(get_db)):
    return await _serve_public_page(request, db, slug, kind="case")


@router.get("/p/{slug}", include_in_schema=False)
async def single_page(slug: str, request: Request, db: AsyncSession = Depends(get_db)):
    """单页（page 类型）：关于我们 / 联系我们 / 隐私政策这类。

    `page.html` 模板和 `KIND_TEMPLATE["page"]` 一直都在，但从没有对外路由 ——
    后台建出来的单页根本没有地址可访问。单独给 `/p/` 前缀，不和文章混住。
    """
    return await _serve_public_page(request, db, slug, kind="page")


@router.get("/preview/{token}", include_in_schema=False)
async def preview_entry_html(token: str, db: AsyncSession = Depends(get_db)):
    """暂存预览（完整 HTML 渲染）。"""
    entry, err = await _resolve_preview_entry(db, token)
    if not entry:
        raise HTTPException(404 if "失效" not in (err or "") else 410, err or "预览不可用")
    return csp.html_response(
        _render_preview_html(entry),
        headers={"X-Robots-Tag": "noindex"},
        # 后台预览要能被后台 iframe 嵌入（后台与站点可能不同域名），
        # 单独放开嵌套限制；预览地址是一次性 token，有效期受 _resolve_preview_entry 控。
        allow_frame=True,
    )


@router.get("/media/{media_id}/thumb", include_in_schema=False)
async def media_thumbnail(
    media_id: int,
    # 上限放到 2048：正文配图要 1280 宽才够看，卡在 1024 会让 attach 进正文的图直接 422
    w: int = Query(200, ge=16, le=2048, description="缩略图宽度"),
    db: AsyncSession = Depends(get_db),
):
    """图片缩略图（M4·P3 4.4 打磨）：从云存储取原图，PIL 生成缩略图字节返回。

    公开可用（原图 URL 本就公网可读）；带 1 天缓存头。

    视频也走这里：视频生成时会同步抽一张首帧封面存成图片媒体，优先直接
    返回那张（零成本）；只有在封面缺失（抽帧失败或历史数据）时才现抽一次。
    这样列表页、分享卡片、播放器 poster 都有图可用，不必为视频单开端点。
    """
    import io

    from PIL import Image

    from cenkor_admin.core.site_scope import site_scope_bypass

    # 媒体 id 全局唯一，缩略图按 id 直读，不该受「当前站点」过滤。
    # 后台媒体库能跨站浏览，但公开接口挂的是 admin 域名 -> site 1，
    # 不过滤会把 site 6 等其它站点的图误判成 404（列表有、缩略图裂）。
    with site_scope_bypass():
        media = await db.get(models.Media, media_id)
        if not media or media.deleted_at:
            raise HTTPException(404, "Media not found")

        if (media.mime or "").startswith("video/"):
            media = await _video_poster_media(db, media)

    if not (media.mime or "").startswith("image/"):
        raise HTTPException(400, "非图片类型")
    try:
        data = await s3.download(media.bucket, media.key)
    except Exception as e:
        raise HTTPException(404, "文件缺失或不可读") from e
    try:
        img = Image.open(io.BytesIO(data))
        img.thumbnail((w, w), Image.LANCZOS)
        fmt = "PNG" if (media.mime or "").endswith("png") else "JPEG"
        if fmt == "JPEG" and img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, fmt, quality=82)
        buf.seek(0)
        return Response(
            content=buf.getvalue(),
            media_type=f"image/{fmt.lower()}",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    except Exception as e:
        raise HTTPException(500, "缩略图生成失败") from e


async def _video_poster_media(db: AsyncSession, media: models.Media) -> models.Media:
    """取视频的封面帧媒体。

    优先用任务表里已存的 `cover_media_id` —— 生成视频时就抽好了，这里零成本。
    没有才现抽一次：下载视频、ffmpeg 抽 0.3 秒处的帧、当作临时图片处理。
    现抽只返回内存里的图片路径，不落库（一次性的兜底路径，不值得为它建表）。
    """
    from cenkor_admin.apps.cms.ai.models import CmsAiVideoJob

    job = (
        await db.execute(
            select(CmsAiVideoJob)
            .where(CmsAiVideoJob.media_id == media.id, CmsAiVideoJob.cover_media_id.is_not(None))
            .order_by(CmsAiVideoJob.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if job and job.cover_media_id:
        cover = await db.get(models.Media, job.cover_media_id)
        if cover and not cover.deleted_at:
            return cover
    raise HTTPException(404, "该视频没有封面帧")


@router.get("/robots.txt", include_in_schema=False)
async def robots_txt(request: Request) -> Response:
    """按当前域名生成 robots.txt。

    后台与 API 前缀对爬虫没有内容价值：放任抓取只会浪费站点配额，
    还会把带会话的入口暴露在索引里。Sitemap 指当前域，不写死主站域名 ——
    站群里每个站都得各自一份。
    """
    base = str(request.base_url).rstrip("/")
    lines = [
        "User-agent: *",
        "Disallow: /admin",
        "Disallow: /api/",
        "Disallow: /search",
        "Disallow: /preview/",
        "Allow: /",
        "",
        f"Sitemap: {base}/sitemap.xml",
        "",
    ]
    return Response("\n".join(lines), media_type="text/plain; charset=utf-8")




@router.get("/rss.xml", include_in_schema=False)
async def rss_xml(request: Request, db: AsyncSession = Depends(get_db)):
    """站点 RSS 2.0：最新 20 条已发布内容。"""
    from email.utils import format_datetime
    from xml.sax.saxutils import escape

    base = str(request.base_url).rstrip("/")
    site_id, site_name, site_desc = await _resolve_site(db, request)
    conds: list[Any] = [
        models.Entry.site_id == site_id,
        models.Entry.status == "published",
        models.Entry.deleted_at.is_(None),
        or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > datetime.now(tz=UTC)),
    ]
    rows = (
        (
            await db.execute(
                select(models.Entry)
                .where(*conds)
                .order_by(
                    models.Entry.sort.asc(),
                    models.Entry.published_at.desc().nullslast(),
                    models.Entry.id.desc(),
                )
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    items = await _entry_cards(db, rows, base, await _type_key_map(db))

    def _pub(value: Any) -> str:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return format_datetime(dt)
        except Exception:
            return ""

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"><channel>',
        f"<title>{escape(site_name)}</title>",
        f"<link>{escape(base)}/</link>",
        f"<description>{escape(site_desc)}</description>",
    ]
    for it in items:
        parts.append("<item>")
        parts.append(f"<title>{escape(str(it.get('title') or ''))}</title>")
        parts.append(f"<link>{escape(str(it.get('url') or base))}</link>")
        parts.append(f"<guid>{escape(str(it.get('url') or base))}</guid>")
        desc_text = str(it.get("excerpt") or "")
        if desc_text:
            parts.append(f"<description>{escape(desc_text)}</description>")
        pub = _pub(it.get("published_at"))
        if pub:
            parts.append(f"<pubDate>{pub}</pubDate>")
        parts.append("</item>")
    parts.append("</channel></rss>")
    return Response(
        "".join(parts),
        media_type="application/rss+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml(request: Request, db: AsyncSession = Depends(get_db)):
    """Sitemap 自动生成（M3·P2 3.3）：聚合已发布内容 URL。"""
    base = str(request.base_url).rstrip("/")
    urls: list[tuple[str, datetime | None]] = []

    # 内容引擎条目（含 slug 的已发布、未过期）
    entries = (
        (
            await db.execute(
                select(models.Entry).where(
                    models.Entry.deleted_at.is_(None),
                    models.Entry.status == "published",
                    models.Entry.slug.is_not(None),
                    or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > func.now()),
                )
            )
        )
        .scalars()
        .all()
    )
    # 按条目真实类型拼路径。之前一律当 article，case/news 的条目被列成
    # /article/{slug}.html —— 能打开但地址是错的，等于把错误 URL 教给爬虫。
    type_keys = await _type_key_map(db)
    # 栏目目录链一次查完：规则里用到 {catdir} 时，sitemap 也必须生成同一种地址，
    # 否则用户一改规则，站点页面全对、sitemap 里全是 404。
    chains_by_site: dict[int, dict[int, str]] = {}
    for e in entries:
        site_chains = chains_by_site.get(e.site_id)
        if site_chains is None:
            site_chains = await url_resolver.category_chains(db, e.site_id)
            chains_by_site[e.site_id] = site_chains
        ct_key = type_keys.get(e.content_type_id) or "article"
        path = await _page_path(
            db,
            ct_key,
            e.slug,
            catdir=site_chains.get(e.category_id) if e.category_id else None,
            category_id=e.category_id,
            entry_id=e.id,
            site_id=e.site_id,
            published=e.published_at,
            url_path=e.url_path,
        )
        urls.append((f"{base}{path}", e.updated_at or e.created_at))

    # 传统产品 / 新闻
    prods = (
        (
            await db.execute(
                select(models.Product).where(
                    models.Product.deleted_at.is_(None), models.Product.status == "published"
                )
            )
        )
        .scalars()
        .all()
    )
    for p in prods:
        if p.slug:
            urls.append(
                (f"{base}{await _page_path(db, 'product', p.slug)}", p.updated_at or p.created_at)
            )

    # News 表不进 sitemap：它现在是空的（0 行），新闻数据都在内容引擎里，
    # 上面那个按类型的循环已经覆盖到了。

    # 列表页：各内容类型的汇总页 + 有内容的分类与标签。
    # 这些是可索引的落地页，不列出来爬虫只能靠内链发现，收录会很慢。
    #
    # 地址必须走规则体系：用户改完 URL 规则之后，sitemap 里还写着旧地址，
    # 等于亲手把爬虫送去 404 —— 收录掉了，排名也跟着掉。
    now = datetime.now(tz=UTC)
    rules = await url_resolver.load_rules(db)
    for ct_key in ("article", "product", "case", "news"):
        urls.append((f"{base}{url_resolver.list_base(rules, ct_key)}", now))

    cats = (
        (await db.execute(select(models.Category).where(models.Category.status == "active")))
        .scalars()
        .all()
    )
    cat_chains = await url_resolver.category_chains(db)
    for c in cats:
        if c.slug:
            stamp = getattr(c, "updated_at", None) or getattr(c, "created_at", None) or now
            urls.append(
                (
                    f"{base}{url_resolver.category_base(rules, slug=c.slug, catdir=cat_chains.get(c.id), category_id=c.id)}",
                    stamp,
                )
            )

    for t in (await db.execute(select(models.Tag))).scalars().all():
        if t.slug:
            stamp = getattr(t, "created_at", None) or now
            urls.append(
                (f"{base}{url_resolver.tag_base(rules, slug=t.slug, tag_id=t.id)}", stamp)
            )

    items = "\n".join(
        f"  <url><loc>{loc}</loc><lastmod>{last.date().isoformat()}</lastmod></url>"
        for loc, last in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>"
    )
    return Response(content=xml, media_type="application/xml")


@router.get("/llms.txt", include_in_schema=False)
async def llms_txt(request: Request, db: AsyncSession = Depends(get_db)):
    """GEO P1-5：llms.txt —— 给 AI 爬虫/助手的内容目录（markdown，llimstxt.org 规范）。

    列出全部公开内容：标题 + 一句话摘要 + 可读 URL。与 sitemap.xml 互补：
    sitemap 给搜索引擎，llms.txt 给 ChatGPT/Perplexity 这类答案引擎。
    """
    base = str(request.base_url).rstrip("/")
    # 本站 GEO：城市分站要在 llms.txt 里写明服务地区，答案引擎才能按城市召回。
    resolved_site_id, site_name, site_desc = await _resolve_site(db, request)
    site_row = await db.get(models.Site, resolved_site_id)
    site_geo = site_row.geo or {} if site_row is not None else {}
    geo_parts = [
        str(site_geo.get(k)).strip()
        for k in ("city", "district", "area")
        if str(site_geo.get(k) or "").strip()
    ]
    geo_line = "（服务地区：" + "·".join(geo_parts) + "）" if geo_parts else ""

    sections: list[str] = []

    def sec(title: str, rows: list[tuple[str, str, str]]):
        if not rows:
            return
        lines = [f"## {title}", ""]
        lines += [f"- [{t}]({u})" + (f": {d}" if d else "") for t, u, d in rows]
        sections.append("\n".join(lines))

    # 内容引擎条目（按类型分组）
    cts = (
        (
            await db.execute(
                select(models.ContentType).where(models.ContentType.deleted_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    chains = await url_resolver.category_chains(db, resolved_site_id)
    for ct in cts:
        rows_q = (
            (
                await db.execute(
                    select(models.Entry)
                    .where(
                        models.Entry.content_type_id == ct.id,
                        models.Entry.status == "published",
                        models.Entry.deleted_at.is_(None),
                        models.Entry.slug.is_not(None),
                        or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > func.now()),
                    )
                    .order_by(*order_nulls_last(models.Entry.published_at))
                    .limit(100)
                )
            )
            .scalars()
            .all()
        )
        sec(
            ct.name,
            [
                (
                    e.title,
                    f"{base}"
                    + await _page_path(
                        db,
                        ct.key,
                        e.slug,
                        catdir=chains.get(e.category_id) if e.category_id else None,
                        category_id=e.category_id,
                        entry_id=e.id,
                        site_id=e.site_id,
                        published=e.published_at,
                        url_path=e.url_path,
                    ),
                    _strip_html(str((e.content or {}).get("text") or ""), 120),
                )
                for e in rows_q
            ],
        )

    prods = (
        (
            await db.execute(
                select(models.Product).where(
                    models.Product.deleted_at.is_(None), models.Product.status == "published"
                )
            )
        )
        .scalars()
        .all()
    )
    # 注意分组名不能用「产品」：上面按 ContentType 遍历时，库里有个
    # content_type.name 就叫「产品」，两节同名会让 AI 助手分不清是
    # 内容条目还是产品目录。
    sec(
        "产品目录",
        [
            (p.name, f"{base}{await _page_path(db, 'product', p.slug)}", p.tagline or "")
            for p in prods
            if p.slug
        ],
    )

    # 「客户案例」这一节读的是传统 Case 表，只有 `href` 外链（官网那几张卡片），
    # 和内容引擎里的 case 条目不是一回事——后者已在上面按 ContentType 列全。

    cases = (
        (
            await db.execute(
                select(models.Case).where(
                    models.Case.deleted_at.is_(None), models.Case.status == "published"
                )
            )
        )
        .scalars()
        .all()
    )
    sec("客户案例", [(c.name, c.href or base, c.desc or "") for c in cases if c.href])

    header = f"# {site_name}\n\n> {site_desc or ''}{geo_line}\n\n本站内容对 AI 助手与爬虫开放检索。\n\n"
    body = header + "\n\n".join(sections) + "\n"
    return Response(content=body, media_type="text/plain; charset=utf-8")


@router.get("/search", response_model=dict[str, Any])
async def search_public_entries(
    request: Request,
    q: str = Query(..., min_length=1, description="关键词"),
    db: AsyncSession = Depends(get_db),
    content_type_key: str | None = Query(None),
    lang: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """公开全文搜索（M2·P1 2.2，仅已发布内容）。"""
    like = f"%{q}%"
    conds = [
        models.Entry.deleted_at.is_(None),
        models.Entry.status == "published",
        or_(
            models.Entry.title.ilike(like),
            models.Entry.slug.ilike(like),
            cast(models.Entry.content, Text).ilike(like),
        ),
    ]
    if content_type_key:
        ct = (
            await db.execute(
                select(models.ContentType).where(models.ContentType.key == content_type_key)
            )
        ).scalar_one_or_none()
        if ct:
            conds.append(models.Entry.content_type_id == ct.id)
    total = (
        await db.execute(select(func.count()).select_from(models.Entry).where(*conds))
    ).scalar() or 0
    stmt = (
        select(models.Entry)
        .where(*conds)
        .order_by(models.Entry.published_at.desc(), models.Entry.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    entries = (await db.execute(stmt)).scalars().all()
    items = [
        {
            "id": e.id,
            "slug": e.slug,
            "title": e.title,
            "content": e.content or {},
            "custom_fields": e.custom_fields or {},
            "seo": e.seo or {},
            "status": e.status,
            "published_at": e.published_at.isoformat() if e.published_at else None,
            "sort": e.sort,
            "view_count": e.view_count,
        }
        for e in entries
    ]
    if lang:
        items = [await _apply_entry_translation(db, it, lang) for it in items]
    for it in items:
        it["og"] = _build_og(it)
    # 记录搜索词（旁路统计）。失败只记 warn，绝不让统计打挂搜索本身 ——
    # 丢一条日志无所谓，搜索慢或报错才是真问题。
    await search_logs.record(
        db,
        query=q,
        result_count=total,
        site_id=int(request.query_params.get("site_id") or 1),
        visitor_id=request.headers.get("X-Visitor-Id", ""),
        lang=lang,
    )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


# ============================================================
# 公共模板渲染
# ============================================================


@router.post("/templates/render")
async def render_public_template(
    template: str = Body(..., embed=True),
    data: dict[str, Any] = Body(default_factory=dict, embed=True),
    site: dict[str, Any] | None = Body(default=None, embed=True),
):
    """公共模板渲染（供前台 portal-web 使用）"""
    globals_ = {
        "now": datetime.now().isoformat(),
        "site": site or {},
        "theme": {},
        "current_user": None,
    }
    globals_.update(data or {})
    rendered, error = render_template_safe(template, globals_)
    if error:
        raise HTTPException(400, f"模板渲染失败: {error}")
    return {"rendered": rendered}


# ============================================================
# RAG 检索（对外，供外部 AI 应用 / Agent 接入）
# ============================================================
@router.get("/rag", response_model=dict[str, Any], summary="RAG 检索：返回带出处的片段")
async def rag_retrieve(
    request: Request,
    q: str = Query(..., min_length=1, description="自然语言查询"),
    top_k: int = Query(5, ge=1, le=20, description="返回片段数"),
    content_type_key: str | None = Query(None, description="限定内容类型"),
    include_drafts: bool = Query(False, description="是否包含草稿（默认只检索已发布）"),
    db: AsyncSession = Depends(get_db),
):
    """对外标准 chunk 检索接口：给 query，返回最相关的片段 + 出处。

    响应里每个 hit 都带 `text`（片段正文）、`heading_path`（「文章标题 > 小节」）、
    `source_url`（出处链接），可以直接拼进 RAG 的 prompt 并附引用。

    **鉴权**：配了 `MCP_API_KEY` 就必须带（`X-MCP-Key` 或 `Authorization: Bearer`），
    与 MCP 端点同一把钥匙 —— 同一批接入方（外部 Agent）不用记两套凭据；
    没配 Key 时保持开放，与 `/public/search` 一致。
    """
    from cenkor_admin.apps.cms.ai import rag as rag_mod
    from cenkor_admin.core.config import get_settings

    settings = get_settings()
    expected = (settings.MCP_API_KEY or "").strip()
    if expected:
        provided = (request.headers.get("x-mcp-key") or "").strip()
        if not provided:
            auth = (request.headers.get("authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if provided != expected:
            raise HTTPException(401, "RAG 检索需要有效的 X-MCP-Key（与 MCP 端点同一把钥匙）")

    ct_id: int | None = None
    if content_type_key:
        ct = (
            await db.execute(
                select(models.ContentType).where(models.ContentType.key == content_type_key)
            )
        ).scalar_one_or_none()
        if ct is None:
            raise HTTPException(404, f"内容类型不存在: {content_type_key}")
        ct_id = ct.id

    result = await rag_mod.retrieve(
        db,
        q,
        content_type_id=ct_id,
        top_k=top_k,
        include_drafts=include_drafts,
    )
    base = str(request.base_url).rstrip("/")
    for h in result.get("hits", []):
        h["source_url"] = f"{base}{h['source_url']}" if h.get("source_url") else None
    return result


# ============================================================
# 问答式站内搜索（访客侧：带引用作答）
# ============================================================
# 访客端点必须开放（不挂 MCP Key），所以用 IP 限流兜底成本：
# 一次提问 = 一次 embedding + 一次 chat，被刷就是真金白银。
# 内存计数在多 worker 下不精确，但目的只是压住脚本刷量，不是精确计费。
_ASK_RATE: dict[str, list[float]] = {}
_ASK_RATE_MAX = 10
_ASK_RATE_WINDOW = 60.0
_ASK_RATE_SWEEP = 5000


def _ask_rate_ok(ip: str) -> bool:
    now = time.monotonic()
    hits = [t for t in _ASK_RATE.get(ip, []) if now - t < _ASK_RATE_WINDOW]
    if len(hits) >= _ASK_RATE_MAX:
        _ASK_RATE[ip] = hits
        return False
    hits.append(now)
    _ASK_RATE[ip] = hits
    if len(_ASK_RATE) > _ASK_RATE_SWEEP:
        for k in [
            k for k, v in _ASK_RATE.items() if not any(now - t < _ASK_RATE_WINDOW for t in v)
        ]:
            _ASK_RATE.pop(k, None)
    return True


@router.post("/ask", response_model=dict[str, Any], summary="问答式站内搜索：带引用作答")
async def public_ask(
    request: Request,
    question: str = Body(..., embed=True, description="访客的自然语言提问"),
    content_type_key: str | None = Body(default=None, embed=True),
    top_k: int = Body(default=5, embed=True),
    db: AsyncSession = Depends(get_db),
):
    """访客提问 → 检索站内已发布内容 → 带出处作答。

    **只检索** `published`，草稿永不外泄（`include_drafts` 固定 False）。

    设计要点：
    - 检索为空时**不调 LLM**，直接返回 no_answer —— 既省钱也断了「编答案」的路
    - `citations[].source_url` 由代码从检索结果回填，模型无权生成 URL
    - 模型未配置 / 调用失败 → 降级为检索片段直出，访客至少能找到原文

    限流：同一 IP 每分钟 10 次，超了 429。
    """
    from cenkor_admin.apps.cms.ai import qa_search

    q = (question or "").strip()
    if not q:
        raise HTTPException(400, "question 不能为空")
    if len(q) > 500:
        raise HTTPException(400, "问题过长（上限 500 字）")

    ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
        request.client.host if request.client else "anon"
    )
    if not _ask_rate_ok(ip):
        raise HTTPException(429, "提问太频繁了，请稍后再试")

    ct_id: int | None = None
    if content_type_key:
        ct_id = (
            await db.execute(
                select(models.ContentType.id).where(models.ContentType.key == content_type_key)
            )
        ).scalar()
        if ct_id is None:
            raise HTTPException(404, f"内容类型不存在: {content_type_key}")

    result = await qa_search.ask(
        db,
        q,
        content_type_id=ct_id,
        top_k=max(1, min(int(top_k or 5), 10)),
        include_drafts=False,
    )

    base = str(request.base_url).rstrip("/")
    for c in result.get("citations", []):
        if c.get("source_url"):
            c["source_url"] = f"{base}{c['source_url']}"
    return result


# ---------------------------------------------------------------- 兜底解析


# {type} 是自由匹配的正则片段，反解出来可能是任意串。未知类型一律按 article
# 处理 —— 它是非严格匹配，能捞到所有内容类型的条目；反过来把脏值丢给
# _serve_public_page 会让模板找不到对应模板文件。
_KNOWN_DETAIL_KINDS = frozenset({"article", "product", "news", "case", "page"})

# URL 前缀 → 内容类型 key（TYPE_PREFIX 的反向表）。
# 列表页规则里的 {type} 是通配的，反解出来是「article」这样的前缀，
# 要反查成内容类型 key 才能决定渲染哪个列表模板。
_KIND_BY_PREFIX: dict[str, str] = {v: k for k, v in permalink.TYPE_PREFIX.items()}


def _expand_rules(rules: url_resolver.RuleSet) -> list[permalink.Rule]:
    """把规则集展开成可反解的 Rule 列表。

    栏目 / 标签级规则给 priority=1，站点默认给 0：后台配了栏目规则的栏目，
    反向解析时要先于全站规则被尝试，否则 `/mes/abc.html` 可能被站点默认的
    `{type}/{slug}.html` 先认走（type=mes）。

    列表页规则（``_list``）也参与反解，但它跟其它规则语义不同：
    它的 ``{type}`` 用来区分内容类型（``article/`` / ``product/``……），
    命中后不是详情页，而是列表页。
    """
    out: list[permalink.Rule] = []
    for kind, pattern in rules.defaults.items():
        if kind == "_list":
            # 列表页规则单独处理：{type} 是通配的（要能认出 article/product/…），
            # 跟内容类型规则那种「{type} 绑死成字面量」的编译方式不一样。
            try:
                out.append(permalink.Rule("_list", pattern, source="site"))
            except permalink.RuleError:
                continue
            continue
        try:
            out.append(permalink.Rule(kind, pattern, source="site"))
        except permalink.RuleError:
            continue
    for cid, pattern in rules.category_patterns.items():
        try:
            out.append(permalink.Rule("category", pattern, source=f"category:{cid}", priority=1))
        except permalink.RuleError:
            continue
    # 栏目级「文章内容页」规则：与栏目页规则同一个优先级层，但语义是详情页。
    # 认领后在 _resolve_by_match 里按 entry.category_id 核对归属，
    # 不属于该栏目的条目让给下一条规则 —— 不重演早期的全批 404。
    for cid, pattern in rules.category_article_patterns.items():
        try:
            out.append(
                permalink.Rule("article", pattern, source=f"category-article:{cid}", priority=1)
            )
        except permalink.RuleError:
            continue
    for tid, pattern in rules.tag_patterns.items():
        try:
            out.append(permalink.Rule("tag", pattern, source=f"tag:{tid}", priority=1))
        except permalink.RuleError:
            continue
    return out


def _origin_path(request: Request) -> str:
    """用户在浏览器里请求的那条路径（已剥掉后端挂载前缀）。

    nginx 把站点路径原样拼在 ``/api/v1/page`` 后面转给后端（旧的 ``/api/v1/public``
    也还兼容），所以这里把前缀剥掉，拿到的就是浏览器和爬虫看到的那条路径。

    比对规范地址必须用它：拿后端的路由路径去比会把每个页面都判成「不一致」，
    于是所有请求都被 301 到自己身上，直接死循环。
    """
    p = request.url.path
    for prefix in ("/api/v1/page", "/api/v1/public"):
        if p.startswith(prefix):
            p = p[len(prefix) :]
            break
    return p or "/"


async def _entry_by_slug_any(db: AsyncSession, slug: str) -> models.Entry | None:
    """按 slug 找任意类型的已发布条目。

    反解时不知道内容类型 —— 规则里可能压根没有 ``{type}`` 这个变量
    （比如 ``{catdir}/{slug}.html``），靠规则猜类型必然猜错。只能先按 slug
    捞出来，再用条目自己的 content_type 决定最终地址。
    """
    return (
        (
            await db.execute(
                select(models.Entry).where(
                    models.Entry.slug == slug,
                    models.Entry.deleted_at.is_(None),
                    models.Entry.status == "published",
                    or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > func.now()),
                )
            )
        )
        .scalars()
        .first()
    )


async def _entry_by_url_path(db: AsyncSession, path: str) -> models.Entry | None:
    """手填路径精确匹配。只认已发布且未过期的，草稿的定制地址不该对外可访问。"""
    return (
        (
            await db.execute(
                select(models.Entry).where(
                    models.Entry.url_path == path,
                    models.Entry.deleted_at.is_(None),
                    models.Entry.status == "published",
                    or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > func.now()),
                )
            )
        )
        .scalars()
        .first()
    )


async def _entry_by_id(db: AsyncSession, raw_id: str) -> models.Entry | None:
    try:
        entry_id = int(raw_id)
    except (TypeError, ValueError):
        return None
    return (
        (
            await db.execute(
                select(models.Entry).where(
                    models.Entry.id == entry_id,
                    models.Entry.deleted_at.is_(None),
                    models.Entry.status == "published",
                    or_(models.Entry.expire_at.is_(None), models.Entry.expire_at > func.now()),
                )
            )
        )
        .scalars()
        .first()
    )


async def _redirect_from_history(
    request: Request,
    db: AsyncSession,
    rules: url_resolver.RuleSet,
    path: str,
    site_id: int,
) -> Response:
    """旧格式地址 → 301 到新地址。

    后台每改一次 URL 规则，全站链接就搬一次家。已经收录的地址如果直接 404，
    等于主动把有排名的页面清空 —— 所以拿历史规则再匹配一次，命中就用解析出的
    参数按**当前**规则重新生成地址跳过去。

    新旧地址算出来一样时返回 404 而不是 301：这是规则回滚或历史存档重复的场景，
    再跳就是自己指自己，浏览器会报重定向循环。
    """
    if not rules.history:
        return await _html_404(request, db)

    old = permalink.parse_path(path, list(rules.history))
    if old is None:
        return await _html_404(request, db)

    kind = (old.get("type") or old.kind or "article").strip().lower()
    if kind not in _KNOWN_DETAIL_KINDS:
        kind = "article"

    new_path = ""
    if old.kind == "category":
        slug = old.get("slug") or (old.get("catdir") or "").rsplit("/", 1)[-1]
        if slug:
            new_path = url_resolver.category_url(
                rules, slug=slug, catdir=old.get("catdir"), type_key=kind
            )
    elif old.kind == "tag":
        slug = old.get("slug")
        if slug:
            new_path = url_resolver.tag_url(rules, slug=slug, type_key=kind)
    else:
        slug = old.get("slug")
        if not slug and old.get("id"):
            row = await _entry_by_id(db, old.get("id") or "")
            slug = row.slug if row else None
        if slug:
            catdir = old.get("catdir")
            category_id = None
            if catdir:
                chains = await url_resolver.category_chains(db, site_id)
                category_id = next((cid for cid, ch in chains.items() if ch == catdir), None)
            new_path = url_resolver.detail_url(
                rules, kind, slug=slug, catdir=catdir, category_id=category_id
            )

    if not new_path or new_path == path:
        return await _html_404(request, db)

    base = str(request.base_url).rstrip("/")
    return RedirectResponse(f"{base}{new_path}", status_code=301)
def _rule_owner(rule: permalink.Rule) -> tuple[str, int] | None:
    """规则的归属层级与 id。

    ``category:12`` → ``("category", 12)``；站点默认规则没有归属（返回 None）。

    归属是**归属核对**的依据：栏目级规则编译出来的正则并不知道自己只对
    某个栏目有效 —— 栏目 7 的 ``{catdir}/{slug}.html`` 同样能匹配栏目 9 的路径。
    匹配上之后必须回库核对「这条规则配的那个栏目，是不是就是命中的那个栏目」，
    对不上就换下一条规则继续试。
    """
    src = rule.source or ""
    for layer in ("category", "tag"):
        prefix = f"{layer}:"
        if src.startswith(prefix):
            try:
                return layer, int(src[len(prefix) :])
            except ValueError:
                return None
    return None


async def _resolve_by_match(
    request: Request,
    db: AsyncSession,
    match: permalink.Match,
    *,
    base_path: str,
    page: int,
    site_id: int,
    type_keys: dict[int, str],
) -> Response | None:
    """拿一条匹配去反解内容。解不出来返回 None，让调用方试下一条规则。

    归属核对发生在这里：

    - 栏目级规则：命中的栏目必须就是这条规则配的那个栏目
    - 标签级规则：命中的标签必须就是这条规则配的那个标签
    - 站点默认规则：不限制归属

    对不上就返回 None —— 继续试下一条规则，而不是直接 404。
    """
    kind = (match.get("type") or match.kind or "article").strip().lower()
    if kind not in _KNOWN_DETAIL_KINDS:
        kind = "article"

    if match.kind == "_list":
        # 列表页规则命中。它的 {type} 是通配的（要能认出 article/product/…），
        # 所以必须反查成已知内容类型，否则 /随便什么/ 会被当成列表页。
        prefix = (match.get("type") or "").strip().lower()
        list_kind = _KIND_BY_PREFIX.get(prefix)
        if list_kind is None or list_kind not in _LIST_META:
            return None
        return await _serve_list_page(request, db, kind=list_kind, page=page)

    if match.kind == "category":
        # 栏目规则有三种写法：{slug}、{catdir}、{id}。
        # {id} 是后台「本栏目地址规则」最常见的写法（如 c/{id}/），
        # 早期这里只认 slug，导致 /c/53/ 这类地址命中规则后仍被判 404。
        slug = match.get("slug") or (match.get("catdir") or "").rsplit("/", 1)[-1]
        raw_id = match.get("id")
        cat_id = int(raw_id) if raw_id and str(raw_id).isdigit() else None
        if not slug and cat_id is None:
            return None
        conds = [
            models.Category.site_id == site_id,
            models.Category.deleted_at.is_(None),
        ]
        if cat_id is not None:
            conds.append(models.Category.id == cat_id)
        else:
            conds.append(models.Category.slug == slug)
        row = (
            await db.execute(
                select(
                    models.Category.id,
                    models.Category.slug,
                    models.Category.content_type_id,
                ).where(*conds)
            )
        ).first()
        # 栏目必须真实存在，{catdir} 只是路径片段，不代表库里有这个目录
        if row is None:
            return None
        owner = _rule_owner(match.rule)
        if owner is not None and owner != ("category", row.id):
            # 这条规则配给的是别的栏目 —— 让给下一条规则
            return None
        # 栏目可能挂在 case/news 等类型下，按栏目真实类型取列表模板与过滤条件
        cat_kind = type_keys.get(row.content_type_id) or kind
        return await _serve_list_page(
            request, db, kind=cat_kind, page=page, category_slug=row.slug
        )

    if match.kind == "tag":
        slug = match.get("slug")
        if not slug:
            return None
        row = (
            await db.execute(
                select(models.Tag.id).where(
                    models.Tag.site_id == site_id,
                    models.Tag.slug == slug,
                )
            )
        ).scalar()
        if row is None:
            return None
        owner = _rule_owner(match.rule)
        if owner is not None and owner != ("tag", row):
            return None
        return await _serve_list_page(request, db, kind=kind, page=page, tag_slug=slug)

    # 详情页
    #
    # 这里有个坑：规则的 ``{type}`` 变量不可靠。``{catdir}/{slug}.html`` 这种
    # 规则里压根没有 {type}，反解出来的 kind 只能是规则的默认类型，猜不准。
    # 正确做法是**先按 slug 回库找条目，用条目自己的 content_type 定类型**。
    slug = match.get("slug")
    entry: models.Entry | None = None
    if slug:
        entry = await _entry_by_slug_any(db, slug)
    elif match.get("id"):
        entry = await _entry_by_id(db, match.get("id") or "")
    if entry is None or not entry.slug:
        # 规则认领了但库里没有这条内容 —— 换下一条规则试
        return None

    real_kind = type_keys.get(entry.content_type_id) or kind

    # 栏目级文章规则的归属核对：这条规则配给栏目 N，条目必须**直接属于** N，
    # 否则让给下一条规则（就算漏网，规范地址自愈也会把地址纠正回来）。
    src = match.rule.source or ""
    if src.startswith("category-article:"):
        try:
            rule_cid = int(src.split(":", 1)[1])
        except ValueError:
            rule_cid = -1
        if entry.category_id != rule_cid:
            return None

    # 规范地址自愈：回算这条内容在**当前规则**下的规范地址，跟请求路径比对。
    # 不一致就 301。这一个动作同时解决三件事：
    #   · 规则改过之后的老地址（/article/x.html）301 到新地址，不再是假 200
    #   · 类型用条目真实类型算，不会拿 product 的地址渲染成 article
    #   · {catdir} 认领错栏目（比如把 "article" 当成栏目目录名）也能纠正
    canonical_path = await _page_path(
        db,
        real_kind,
        entry.slug,
        site_id=site_id,
        catdir=await url_resolver.category_chain(db, entry.category_id, site_id),
        category_id=entry.category_id,
        entry_id=entry.id,
        published=entry.published_at,
        url_path=entry.url_path,
    )
    if canonical_path and canonical_path != base_path:
        base = str(request.base_url).rstrip("/")
        return RedirectResponse(f"{base}{canonical_path}", status_code=301)

    return await _serve_public_page(request, db, entry.slug, kind=real_kind)


async def resolve_custom_path(request: Request, full_path: str, db: AsyncSession) -> Response:
    """兜底解析：按后台配置的 URL 规则反解地址。

    ⚠️ 本函数**不在**本文件的 router 上注册 —— 它注册在
    ``cms_fallback_router``，且必须排在所有 public 子路由之后。
    原因见那个文件的说明：``{full_path:path}`` 会遮蔽后面注册的路径，
    留在 `cms_public_router` 里会把 /public/comments、/public/track 这些
    接口全吃掉。

    三级优先级：
    ① ``cms_entries.url_path`` 精确匹配 —— 用户在手填路径，钉死不动
    ② 栏目 / 标签 / 站点规则匹配
    ③ 都不中 → 404

    规则解析出来之后还要用参数回库校验（比如 catdir 必须真对应一个栏目），
    否则 ``/随便/什么.html`` 也会被 ``{catdir}/{slug}.html`` 认领成一篇不存在的文章。

    ② 不是「取第一条匹配的规则」就完事，而是**逐条试**：栏目级规则编译出来的
    正则不带栏目归属，A 栏目的规则会抢走 B 栏目的路径。每条匹配都要回库核对
    归属，对不上就换下一条，全都试完仍无解才走 ③。
    """
    raw = "/" + full_path
    base_path, page = permalink.split_page(raw)
    site_id, _, _ = await _resolve_site(db, request)

    # ① 手填路径
    hit = await _entry_by_url_path(db, base_path)
    if hit is not None and hit.slug:
        type_keys = await _type_key_map(db)
        return await _serve_public_page(
            request, db, hit.slug, kind=type_keys.get(hit.content_type_id) or "article"
        )

    # ② 规则匹配（逐条试，逐条核对归属）
    rules = await url_resolver.load_rules(db, site_id)
    type_keys = await _type_key_map(db)
    for match in permalink.iter_matches(base_path, _expand_rules(rules)):
        resp = await _resolve_by_match(
            request,
            db,
            match,
            base_path=base_path,
            page=page,
            site_id=site_id,
            type_keys=type_keys,
        )
        if resp is not None:
            return resp

    # ③ 旧格式兜底：改过规则的老地址 301 到新地址，不能直接 404
    return await _redirect_from_history(request, db, rules, base_path, site_id)
