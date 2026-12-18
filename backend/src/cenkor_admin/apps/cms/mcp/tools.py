"""MCP 工具集 · 定义与实现

每个工具 = 一段 JSON Schema（给模型看）+ 一个 async 实现。
所有工具都拿同一个 AsyncSession，事务由调用方（server 层）控制。

写权限：MCP_ALLOW_WRITE 打开才允许 create/update/publish/delete。
默认允许（因为访问本身已经需要 MCP_API_KEY），但可以在 .env 里一键锁成只读。

分级注解（对齐 MCP Tool Annotations）：
- ``readonly``      → readOnlyHint：不产生任何写副作用
- ``destructive``   → destructiveHint：软删除/恢复等会改变或移除数据的动作
- ``idempotent``    → idempotentHint：重复调用结果一致

破坏性动作与对外发布动作要求 ``confirm`` 等于约定确认词才落库，
否则只返回提示、不产生写副作用。

站点隔离说明：MCP 会话当前未绑定单站点上下文（沿用既有 fail-open 行为），
按站点的数据范围隔离属 P1 权限项，不在本模块擅自实现。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import permission_matches
from cenkor_admin.apps.cms.ai import copilot
from cenkor_admin.apps.cms.ai.search import semantic_search
from cenkor_admin.apps.cms.models import (
    Category,
    ContentType,
    Entry,
    FieldDefinition,
    Media,
    Product,
    SiteConfig,
)
from cenkor_admin.core.config import get_settings
from cenkor_admin.core.llm import LLMNotConfiguredError
from cenkor_admin.core.repository import paginate


class McpNotFoundError(Exception):
    """资源不存在（对齐 REST 的 404）。与参数非法（ValueError）区分错误码。"""

# 写/破坏动作的确认词。未带正确确认词时只回提示，不落库。
CONFIRM_PUBLISH = "同意发布"
CONFIRM_DELETE = "同意删除"
CONFIRM_RESTORE = "同意恢复"

_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100

# 对齐 REST 侧的 RBAC 权限码（api/deps.permission_matches 支持通配 :*）。
# MCP 无登录用户身份，授予集合来自配置 MCP_PERMISSIONS；下一期绑角色后由角色权限填入。
PERM_READ = "cms:entries:read"
PERM_WRITE = "cms:entries:write"


def _granted_permissions() -> set[str]:
    """解析当前密钥被授予的权限码。空配置 = 默认授予读 + 写（兼容历史行为）。"""
    raw = str(getattr(get_settings(), "MCP_PERMISSIONS", "") or "").strip()
    if not raw:
        return {PERM_READ, PERM_WRITE}
    return {code.strip() for code in raw.split(",") if code.strip()}


def _require_permission(tool: dict[str, Any]) -> None:
    """调度前校验：工具所需权限点必须在授予集合内（支持通配匹配）。"""
    need = tool.get("perm")
    if not need:
        return
    granted = _granted_permissions()
    if not any(permission_matches(have, need) for have in granted):
        raise PermissionError(
            f"MCP 当前密钥缺少权限点 {need}，该工具不可用（可在 .env 的 MCP_PERMISSIONS 授予）"
        )


def _limit(args: dict[str, Any]) -> int:
    try:
        n = int(args.get("limit") or _DEFAULT_LIMIT)
    except (TypeError, ValueError):
        n = _DEFAULT_LIMIT
    return max(1, min(n, _MAX_LIMIT))


def _paging(args: dict[str, Any]) -> tuple[int, int]:
    """对齐 REST 的 page/page_size；旧 ``limit`` 作为 page_size 别名继续生效。"""
    try:
        page = int(args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)
    raw_size = args.get("page_size", args.get("limit", _DEFAULT_LIMIT))
    try:
        size = int(raw_size)
    except (TypeError, ValueError):
        size = _DEFAULT_LIMIT
    return page, max(1, min(size, _MAX_LIMIT))


def _page_payload(
    mapped: list[dict[str, Any]],
    total: int,
    page: int,
    page_size: int,
    entity_key: str,
) -> dict[str, Any]:
    """统一分页响应：REST 字段（items/total/page/page_size）+ 旧字段兼容。

    ``items``/``results``/实体复数键同源；``count`` 是本页条数，``total`` 是全量条数，
    避免把「本页几条」误当成「总共几条」。
    """
    return {
        "items": mapped,
        "results": mapped,
        entity_key: mapped,
        "total": int(total),
        "count": len(mapped),
        "page": page,
        "page_size": page_size,
    }


def _require_write() -> None:
    if not getattr(get_settings(), "MCP_ALLOW_WRITE", True):
        raise PermissionError("MCP 写操作已被禁用（MCP_ALLOW_WRITE=false），当前为只读模式")


def _require_confirm(args: dict[str, Any], action: str, word: str) -> None:
    """高风险写动作的二次确认：confirm 必须等于约定确认词，否则不落库。"""
    if str(args.get("confirm", "") or "") != word:
        raise PermissionError(f"{action} 需要 confirm=\"{word}\"；本次未落库")


async def _content_type_by_key(session: AsyncSession, key: str) -> ContentType:
    ct = (
        await session.execute(select(ContentType).where(ContentType.key == key))
    ).scalar_one_or_none()
    if ct is None:
        raise ValueError(f"内容类型 {key} 不存在")
    return ct


# ---------------------------------------------------------------------------
# 只读工具：内容类型
# ---------------------------------------------------------------------------


async def _list_content_types(session: AsyncSession, args: dict[str, Any]) -> Any:
    rows = (await session.execute(select(ContentType).order_by(ContentType.key))).scalars().all()
    counts = {}
    for ct_id, cnt in (
        await session.execute(
            select(FieldDefinition.content_type_id, func.count())
            .where(FieldDefinition.status == "active")
            .group_by(FieldDefinition.content_type_id)
        )
    ).all():
        counts[ct_id] = int(cnt)

    return [
        {
            "key": ct.key,
            "name": ct.name,
            "description": ct.description,
            "translatable": ct.translatable,
            "field_count": counts.get(ct.id, 0),
        }
        for ct in rows
    ]


async def _describe_content_type(session: AsyncSession, args: dict[str, Any]) -> Any:
    key = str(args.get("key") or "").strip()
    if not key:
        raise ValueError("缺少参数 key")
    ct = await _content_type_by_key(session, key)

    fields = (
        (
            await session.execute(
                select(FieldDefinition)
                .where(FieldDefinition.content_type_id == ct.id, FieldDefinition.status == "active")
                .order_by(FieldDefinition.sort)
            )
        )
        .scalars()
        .all()
    )

    return {
        "key": ct.key,
        "name": ct.name,
        "description": ct.description,
        "supports_category": ct.supports_category,
        "supports_tags": ct.supports_tags,
        "translatable": ct.translatable,
        "fields": [
            {
                "field_key": f.field_key,
                "label": f.label,
                "field_type": f.field_type,
                "required": f.required,
                "choices": (
                    (f.options or {}).get("choices") if isinstance(f.options, dict) else None
                ),
                "validation": f.validation,
            }
            for f in fields
        ],
    }


# ---------------------------------------------------------------------------
# 只读工具：内容条目
# ---------------------------------------------------------------------------


async def _search_content(session: AsyncSession, args: dict[str, Any]) -> Any:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("缺少参数 query")

    hits = await semantic_search(
        session,
        query,
        content_type_key=args.get("content_type_key"),
        lang=str(args.get("lang") or "base"),
        limit=int(args.get("limit") or 10),
        include_drafts=bool(args.get("include_drafts", False)),
    )
    return {"query": query, "count": len(hits), "results": [h.as_dict() for h in hits]}


async def _get_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    entry: Entry | None = None
    if args.get("entry_id"):
        entry = (
            await session.execute(
                select(Entry).where(Entry.id == int(args["entry_id"]), Entry.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
    elif args.get("slug"):
        stmt = select(Entry).where(Entry.slug == str(args["slug"]), Entry.deleted_at.is_(None))
        if args.get("content_type_key"):
            ct = await _content_type_by_key(session, str(args["content_type_key"]))
            stmt = stmt.where(Entry.content_type_id == ct.id)
        entry = (await session.execute(stmt)).scalars().first()
    else:
        raise ValueError("需要 entry_id 或 slug 之一")

    if entry is None:
        raise McpNotFoundError("条目不存在")

    ct = (
        await session.execute(select(ContentType).where(ContentType.id == entry.content_type_id))
    ).scalar_one_or_none()

    return {
        "entry_id": entry.id,
        "content_type_key": ct.key if ct else "",
        "title": entry.title,
        "slug": entry.slug,
        "status": entry.status,
        "content": entry.content,
        "custom_fields": entry.custom_fields,
        "seo": entry.seo,
        "published_at": entry.published_at.isoformat() if entry.published_at else None,
        "updated_at": entry.updated_at.isoformat() if entry.updated_at else None,
    }


# ---------------------------------------------------------------------------
# 只读工具：栏目
# ---------------------------------------------------------------------------


async def _list_categories(session: AsyncSession, args: dict[str, Any]) -> Any:
    stmt = select(Category).where(Category.deleted_at.is_(None))
    ct_key = str(args.get("content_type_key") or "").strip()
    if ct_key:
        ct = await _content_type_by_key(session, ct_key)
        stmt = stmt.where(Category.content_type_id == ct.id)
    page, page_size = _paging(args)
    data = await paginate(
        session, stmt.order_by(Category.sort, Category.id), page=page, page_size=page_size
    )
    rows = data["items"]

    ct_ids = {r.content_type_id for r in rows}
    ct_map = {}
    if ct_ids:
        for ct in (await session.execute(select(ContentType).where(ContentType.id.in_(ct_ids)))).scalars().all():
            ct_map[ct.id] = ct.key

    mapped = [
        {
            "id": c.id,
            "parent_id": c.parent_id,
            "content_type_key": ct_map.get(c.content_type_id, ""),
            "slug": c.slug,
            "name": c.name,
            "description": c.description,
            "status": c.status,
            "sort": c.sort,
        }
        for c in rows
    ]
    return _page_payload(mapped, data["total"], page, page_size, "categories")


async def _get_category(session: AsyncSession, args: dict[str, Any]) -> Any:
    stmt = select(Category).where(Category.deleted_at.is_(None))
    if args.get("category_id"):
        stmt = stmt.where(Category.id == int(args["category_id"]))
    elif args.get("slug"):
        stmt = stmt.where(Category.slug == str(args["slug"]))
    else:
        raise ValueError("需要 category_id 或 slug 之一")

    cat = (await session.execute(stmt)).scalar_one_or_none()
    if cat is None:
        raise McpNotFoundError("栏目不存在")

    ct = (
        await session.execute(select(ContentType).where(ContentType.id == cat.content_type_id))
    ).scalar_one_or_none()

    return {
        "id": cat.id,
        "parent_id": cat.parent_id,
        "content_type_key": ct.key if ct else "",
        "slug": cat.slug,
        "name": cat.name,
        "description": cat.description,
        "seo": cat.seo,
        "status": cat.status,
        "sort": cat.sort,
    }


# ---------------------------------------------------------------------------
# 只读工具：产品
# ---------------------------------------------------------------------------


async def _list_products(session: AsyncSession, args: dict[str, Any]) -> Any:
    stmt = select(Product).where(Product.deleted_at.is_(None))
    line = str(args.get("line") or "").strip()
    if line:
        stmt = stmt.where(Product.line == line)
    page, page_size = _paging(args)
    data = await paginate(
        session, stmt.order_by(Product.sort, Product.id), page=page, page_size=page_size
    )
    rows = data["items"]

    mapped = [
        {
            "id": p.id,
            "slug": p.slug,
            "name": p.name,
            "chinese_name": p.chinese_name,
            "tagline": p.tagline,
            "line": p.line,
            "stack": p.stack,
            "status": p.status,
            "is_flagship": p.is_flagship,
            "is_open_source": p.is_open_source,
            "sort": p.sort,
        }
        for p in rows
    ]
    return _page_payload(mapped, data["total"], page, page_size, "products")


async def _get_product(session: AsyncSession, args: dict[str, Any]) -> Any:
    stmt = select(Product).where(Product.deleted_at.is_(None))
    if args.get("product_id"):
        stmt = stmt.where(Product.id == int(args["product_id"]))
    elif args.get("slug"):
        stmt = stmt.where(Product.slug == str(args["slug"]))
    else:
        raise ValueError("需要 product_id 或 slug 之一")

    p = (await session.execute(stmt)).scalar_one_or_none()
    if p is None:
        raise McpNotFoundError("产品不存在")

    return {
        "id": p.id,
        "slug": p.slug,
        "name": p.name,
        "chinese_name": p.chinese_name,
        "tagline": p.tagline,
        "line": p.line,
        "stack": p.stack,
        "desc": p.desc,
        "features": p.features,
        "github_url": p.github_url,
        "demo_url": p.demo_url,
        "website_url": p.website_url,
        "license": p.license,
        "status": p.status,
        "custom_fields": p.custom_fields,
        "seo_title": p.seo_title,
        "seo_description": p.seo_description,
        "seo_keywords": p.seo_keywords,
    }


# ---------------------------------------------------------------------------
# 只读工具：媒体库 / 站点配置
# ---------------------------------------------------------------------------


async def _list_media(session: AsyncSession, args: dict[str, Any]) -> Any:
    stmt = select(Media).where(Media.deleted_at.is_(None))
    mime_prefix = str(args.get("mime_prefix") or "").strip()
    if mime_prefix:
        stmt = stmt.where(Media.mime.like(f"{mime_prefix}%"))
    page, page_size = _paging(args)
    data = await paginate(
        session, stmt.order_by(Media.created_at.desc(), Media.id),
        page=page, page_size=page_size,
    )
    rows = data["items"]

    mapped = [
        {
            "id": m.id,
            "url": m.url,
            "mime": m.mime,
            "size": m.size,
            "width": m.width,
            "height": m.height,
            "alt": m.alt,
            "bucket": m.bucket,
            "key": m.key,
        }
        for m in rows
    ]
    return _page_payload(mapped, data["total"], page, page_size, "media")


async def _get_site_config(session: AsyncSession, args: dict[str, Any]) -> Any:
    key = str(args.get("key") or "").strip()
    if not key:
        raise ValueError("缺少参数 key")
    cfg = (
        await session.execute(select(SiteConfig).where(SiteConfig.key == key))
    ).scalar_one_or_none()
    if cfg is None:
        raise McpNotFoundError(f"站点配置 {key} 不存在")
    return {"key": cfg.key, "value": cfg.value, "description": cfg.description}


# ---------------------------------------------------------------------------
# 写工具：内容条目
# ---------------------------------------------------------------------------


async def _create_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    _require_write()
    ct_key = str(args.get("content_type_key") or "").strip()
    title = str(args.get("title") or "").strip()
    if not ct_key or not title:
        raise ValueError("需要 content_type_key 与 title")

    ct = await _content_type_by_key(session, ct_key)

    entry = Entry(
        content_type_id=ct.id,
        title=title[:200],
        slug=(str(args.get("slug")).strip()[:120] if args.get("slug") else None),
        content=args.get("content") if isinstance(args.get("content"), dict) else {},
        custom_fields=(
            args.get("custom_fields") if isinstance(args.get("custom_fields"), dict) else {}
        ),
        seo=args.get("seo") if isinstance(args.get("seo"), dict) else {},
        status="draft",  # Agent 只能建草稿，发布必须走 publish 且有权限
    )
    session.add(entry)
    await session.commit()
    await session.refresh(entry)

    logger.info("mcp.entry_created", entry_id=entry.id, ct=ct_key)
    return {"entry_id": entry.id, "status": entry.status, "title": entry.title}


async def _update_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    _require_write()
    entry_id = args.get("entry_id")
    if not entry_id:
        raise ValueError("缺少参数 entry_id")

    entry = (
        await session.execute(
            select(Entry).where(Entry.id == int(entry_id), Entry.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if entry is None:
        raise ValueError(f"条目 {entry_id} 不存在")

    changed: list[str] = []
    if isinstance(args.get("title"), str) and args["title"].strip():
        entry.title = args["title"].strip()[:200]
        changed.append("title")
    if isinstance(args.get("content"), dict):
        entry.content = {**(entry.content or {}), **args["content"]}
        changed.append("content")
    if isinstance(args.get("custom_fields"), dict):
        entry.custom_fields = {**(entry.custom_fields or {}), **args["custom_fields"]}
        changed.append("custom_fields")
    if isinstance(args.get("seo"), dict):
        entry.seo = {**(entry.seo or {}), **args["seo"]}
        changed.append("seo")
    if isinstance(args.get("slug"), str) and args["slug"].strip():
        entry.slug = args["slug"].strip()[:120]
        changed.append("slug")

    if not changed:
        raise ValueError("没有可更新的字段")

    await session.commit()
    logger.info("mcp.entry_updated", entry_id=entry.id, fields=changed)
    return {"entry_id": entry.id, "updated_fields": changed, "status": entry.status}


async def _publish_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    _require_write()
    _require_confirm(args, "发布条目", CONFIRM_PUBLISH)
    entry_id = args.get("entry_id")
    if not entry_id:
        raise ValueError("缺少参数 entry_id")

    entry = (
        await session.execute(
            select(Entry).where(Entry.id == int(entry_id), Entry.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if entry is None:
        raise ValueError(f"条目 {entry_id} 不存在")

    entry.status = "published"
    entry.published_at = entry.published_at or datetime.now(UTC)
    await session.commit()
    logger.info("mcp.entry_published", entry_id=entry.id)
    # [P2C] Agent 自己调用的发布会走另一条路径，事件必须补上
    try:
        from cenkor_admin.core.hooks import dispatch as _dispatch

        await _dispatch("entry.published", entry=entry, db=session, user=None)
    except Exception as _de:
        logger.warning("mcp.publish_dispatch_failed", error=str(_de))
    return {"entry_id": entry.id, "status": "published"}


async def _delete_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    """软删除条目（破坏性，可由 cms_restore_entry 恢复）。"""
    _require_write()
    _require_confirm(args, "删除条目", CONFIRM_DELETE)
    entry_id = args.get("entry_id")
    if not entry_id:
        raise ValueError("缺少参数 entry_id")

    entry = (
        await session.execute(
            select(Entry).where(Entry.id == int(entry_id), Entry.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if entry is None:
        raise ValueError(f"条目 {entry_id} 不存在或已删除")

    entry.deleted_at = datetime.now(UTC)
    await session.commit()
    logger.info("mcp.entry_deleted", entry_id=entry.id)
    return {"entry_id": entry.id, "deleted": True}


async def _restore_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    """恢复已软删除的条目（破坏性动作的可逆操作）。"""
    _require_write()
    _require_confirm(args, "恢复条目", CONFIRM_RESTORE)
    entry_id = args.get("entry_id")
    if not entry_id:
        raise ValueError("缺少参数 entry_id")

    entry = (
        await session.execute(
            select(Entry).where(Entry.id == int(entry_id), Entry.deleted_at.is_not(None))
        )
    ).scalar_one_or_none()
    if entry is None:
        raise ValueError(f"条目 {entry_id} 不存在或未处于删除状态")

    entry.deleted_at = None
    await session.commit()
    logger.info("mcp.entry_restored", entry_id=entry.id)
    return {"entry_id": entry.id, "restored": True, "status": entry.status}


# ---------------------------------------------------------------------------
# 写工具：内容模型 / AI 起草 / 翻译
# ---------------------------------------------------------------------------


async def _create_content_type(session: AsyncSession, args: dict[str, Any]) -> Any:
    _require_write()
    description = str(args.get("description") or "").strip()
    if len(description) < 4:
        raise ValueError("请描述要管理什么内容、有哪些字段")

    spec = await copilot.propose_content_type(
        session,
        description,
        locale=str(args.get("locale") or "zh-CN"),
    )

    # 默认只返回草案。confirm=true 才真的建，避免 Agent 自作主张改 schema
    if not bool(args.get("confirm", False)):
        spec["_note"] = "这是草案，未落库。确认无误后带 confirm=true 再调一次即可创建。"
        return spec

    ct = await copilot.apply_content_type(session, spec)
    return {"created": True, "id": ct.id, "key": ct.key, "name": ct.name}


async def _translate_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    _require_write()
    entry_id = args.get("entry_id")
    langs = args.get("langs")
    if not entry_id or not isinstance(langs, list) or not langs:
        raise ValueError("需要 entry_id 与 langs（语言代码数组）")

    entry = (
        await session.execute(
            select(Entry).where(Entry.id == int(entry_id), Entry.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if entry is None:
        raise ValueError(f"条目 {entry_id} 不存在")

    return await copilot.translate_entry(
        session, entry, [str(lg) for lg in langs], overwrite=bool(args.get("overwrite", False))
    )


async def _ai_draft_entry(session: AsyncSession, args: dict[str, Any]) -> Any:
    """AI 起草：只返回草稿内容，不落库（落库请用 cms_create_entry）。"""
    ct_key = str(args.get("content_type_key") or "").strip()
    brief = str(args.get("brief") or "").strip()
    if not ct_key or not brief:
        raise ValueError("需要 content_type_key 与 brief（素材/大纲）")

    ct = await _content_type_by_key(session, ct_key)

    draft = await copilot.draft_entry(session, ct.id, brief, lang=str(args.get("lang") or "zh-CN"))
    await session.commit()
    return draft


# ---------------------------------------------------------------------------
# 工具注册表
# ---------------------------------------------------------------------------


def _tool(
    name: str,
    description: str,
    input_schema: dict[str, Any],
    handler: Callable[..., Any],
    *,
    readonly: bool,
    perm: str,
    destructive: bool = False,
    idempotent: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": input_schema,
        "handler": handler,
        "readonly": readonly,
        "destructive": destructive,
        "idempotent": idempotent,
        "perm": perm,
    }


TOOLS: list[dict[str, Any]] = [
    _tool(
        "cms_list_content_types",
        "列出这个 CMS 里所有内容类型（内容模型），返回 key、名称、字段数量。"
        "不确定有哪些内容时先调这个。",
        {"type": "object", "properties": {}, "required": []},
        _list_content_types,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_describe_content_type",
        "查看某个内容类型的完整字段定义（字段名、类型、是否必填、可选值）。"
        "创建条目之前必须先调它确认字段。",
        {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "内容类型 key，如 customer_case"}
            },
            "required": ["key"],
        },
        _describe_content_type,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_search_content",
        "按语义搜索内容。不需要精确关键词，用自然语言描述想找什么即可"
        "（例：'帮客户省电的制造业案例'）。返回按相关度排序的条目列表和摘要片段。",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "自然语言查询"},
                "content_type_key": {"type": "string", "description": "限定内容类型（可选）"},
                "limit": {"type": "integer", "description": "返回条数，默认 10", "default": 10},
                "lang": {
                    "type": "string",
                    "description": "检索语言，base 为原文，或 zh-CN / en-US 等",
                    "default": "base",
                },
                "include_drafts": {
                    "type": "boolean",
                    "description": "是否包含草稿，默认 false（只看已发布）",
                    "default": False,
                },
            },
            "required": ["query"],
        },
        _search_content,
        readonly=True,
        perm=PERM_READ,
    ),
    _tool(
        "cms_get_entry",
        "按 entry_id 或 slug 取单条内容的完整正文与自定义字段。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "slug": {"type": "string"},
                "content_type_key": {"type": "string", "description": "配合 slug 使用时消歧"},
            },
            "required": [],
        },
        _get_entry,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_list_categories",
        "列出栏目（可按内容类型过滤），返回栏目 id、父级、slug、名称、状态与排序。",
        {
            "type": "object",
            "properties": {
                "content_type_key": {"type": "string", "description": "限定内容类型（可选）"},
                "page": {"type": "integer", "description": "页码，从 1 开始，默认 1", "default": 1},
                "page_size": {"type": "integer", "description": "每页条数，默认 20，上限 100（旧参数 limit 仍兼容）", "default": 20},
            },
            "required": [],
        },
        _list_categories,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_get_category",
        "按 category_id 或 slug 取单个栏目详情（含简介与 SEO 配置）。",
        {
            "type": "object",
            "properties": {
                "category_id": {"type": "integer"},
                "slug": {"type": "string"},
            },
            "required": [],
        },
        _get_category,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_list_products",
        "列出产品（可按产品线 line 过滤），返回 slug、名称、标语、产品线、状态等摘要。",
        {
            "type": "object",
            "properties": {
                "line": {"type": "string", "description": "产品线筛选（可选），如 enterprise/ai/manufacturing"},
                "page": {"type": "integer", "description": "页码，从 1 开始，默认 1", "default": 1},
                "page_size": {"type": "integer", "description": "每页条数，默认 20，上限 100（旧参数 limit 仍兼容）", "default": 20},
            },
            "required": [],
        },
        _list_products,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_get_product",
        "按 product_id 或 slug 取单个产品完整详情（简介、特性、链接、SEO 字段）。",
        {
            "type": "object",
            "properties": {
                "product_id": {"type": "integer"},
                "slug": {"type": "string"},
            },
            "required": [],
        },
        _get_product,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_list_media",
        "列出媒体库素材（可按 MIME 前缀过滤，如 image/），返回 url、类型、尺寸与 ALT。",
        {
            "type": "object",
            "properties": {
                "mime_prefix": {"type": "string", "description": "MIME 前缀筛选，如 image/、video/"},
                "page": {"type": "integer", "description": "页码，从 1 开始，默认 1", "default": 1},
                "page_size": {"type": "integer", "description": "每页条数，默认 20，上限 100（旧参数 limit 仍兼容）", "default": 20},
            },
            "required": [],
        },
        _list_media,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_get_site_config",
        "按 key 读取站点配置 KV（品牌名、SEO 默认值、联系方式等）。",
        {
            "type": "object",
            "properties": {"key": {"type": "string", "description": "配置键，如 brand.name"}},
            "required": ["key"],
        },
        _get_site_config,
        readonly=True,
        perm=PERM_READ,
        idempotent=True,
    ),
    _tool(
        "cms_create_content_type",
        "用一句自然语言描述，创建新的内容类型（内容模型）。"
        "默认只返回草案不落库；确认后带 confirm=true 再调一次才会真正创建。",
        {
            "type": "object",
            "properties": {
                "description": {
                    "type": "string",
                    "description": "业务描述，说明要管什么内容、有哪些字段",
                },
                "locale": {"type": "string", "default": "zh-CN"},
                "confirm": {
                    "type": "boolean",
                    "default": False,
                    "description": "为 true 才真正创建",
                },
            },
            "required": ["description"],
        },
        _create_content_type,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_ai_draft_entry",
        "让 AI 根据素材/大纲起草一条内容（不落库，返回草稿 JSON）。"
        "拿到草稿后可用 cms_create_entry 落库。",
        {
            "type": "object",
            "properties": {
                "content_type_key": {"type": "string"},
                "brief": {"type": "string", "description": "素材或大纲"},
                "lang": {"type": "string", "default": "zh-CN"},
            },
            "required": ["content_type_key", "brief"],
        },
        _ai_draft_entry,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_create_entry",
        "新建一条内容草稿。注意：只能创建草稿（draft），发布需调 cms_publish_entry。",
        {
            "type": "object",
            "properties": {
                "content_type_key": {"type": "string"},
                "title": {"type": "string"},
                "slug": {"type": "string"},
                "content": {"type": "object", "description": "正文结构，如 {summary, body}"},
                "custom_fields": {"type": "object", "description": "自定义字段键值对"},
                "seo": {"type": "object"},
            },
            "required": ["content_type_key", "title"],
        },
        _create_entry,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_update_entry",
        "更新已有内容的字段。传入的 content/custom_fields/seo 会与现有值合并，不是整体替换。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "title": {"type": "string"},
                "slug": {"type": "string"},
                "content": {"type": "object"},
                "custom_fields": {"type": "object"},
                "seo": {"type": "object"},
            },
            "required": ["entry_id"],
        },
        _update_entry,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_translate_entry",
        "把一条内容翻译成指定语言（AI 翻译，保留结构和 markdown），译文以草稿存入。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "langs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": '如 ["en-US","ja-JP"]',
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            "required": ["entry_id", "langs"],
        },
        _translate_entry,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_publish_entry",
        "发布一条草稿内容，使其对公众可见。属于对外可见动作，需带 confirm=\"同意发布\"。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "confirm": {
                    "type": "string",
                    "description": "必须填 \"同意发布\" 才真正发布",
                },
            },
            "required": ["entry_id"],
        },
        _publish_entry,
        readonly=False,
        perm=PERM_WRITE,
    ),
    _tool(
        "cms_delete_entry",
        "软删除一条条目（破坏性，可由 cms_restore_entry 恢复）。需带 confirm=\"同意删除\"。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "confirm": {
                    "type": "string",
                    "description": "必须填 \"同意删除\" 才执行删除",
                },
            },
            "required": ["entry_id"],
        },
        _delete_entry,
        readonly=False,
        perm=PERM_WRITE,
        destructive=True,
    ),
    _tool(
        "cms_restore_entry",
        "恢复一条已软删除的条目。需带 confirm=\"同意恢复\"。",
        {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "confirm": {
                    "type": "string",
                    "description": "必须填 \"同意恢复\" 才执行恢复",
                },
            },
            "required": ["entry_id"],
        },
        _restore_entry,
        readonly=False,
        perm=PERM_WRITE,
        destructive=True,
    ),
]

TOOL_MAP: dict[str, dict[str, Any]] = {t["name"]: t for t in TOOLS}


def tool_catalog() -> list[dict[str, Any]]:
    """给 tools/list 用的纯净版（去掉 handler 这种不可序列化字段）。"""
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "inputSchema": t["inputSchema"],
            "annotations": {
                "readOnlyHint": t["readonly"],
                "destructiveHint": t.get("destructive", False),
                "idempotentHint": t.get("idempotent", False),
            },
        }
        for t in TOOLS
    ]


async def call_tool_result(
    session: AsyncSession, name: str, arguments: dict[str, Any]
) -> tuple[Any, str]:
    """执行工具，返回 (结构化结果, 文本摘要)。异常向上抛，由 server 层包成 isError。"""
    tool = TOOL_MAP.get(name)
    if tool is None:
        raise ValueError(f"未知工具：{name}")

    # 调度前做权限点校验；拒绝路径不触碰 handler，不产生任何写副作用。
    _require_permission(tool)
    handler: Callable[..., Any] = tool["handler"]
    result = await handler(session, arguments or {})
    try:
        text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        text = str(result)
    return result, text


async def call_tool(session: AsyncSession, name: str, arguments: dict[str, Any]) -> str:
    """兼容旧接口：只返回文本摘要。"""
    _, text = await call_tool_result(session, name, arguments)
    return text


__all__ = [
    "TOOLS",
    "TOOL_MAP",
    "LLMNotConfiguredError",
    "McpNotFoundError",
    "call_tool",
    "call_tool_result",
    "tool_catalog",
]
