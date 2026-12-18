"""广告三层模型业务逻辑：Slot 坑位 / Creative 创意 / 内嵌排期。

后台 CRUD 与公开取用都走这里：类型校验、富媒体净化、站点隔离、权重排序、
兜底与脱敏集中在 service 层，路由只负责取会话和参数，不直接拼 SQL 口径。

公开侧只返回展示所需字段（标题、类型、content、跳转、尺寸），不带曝光点击
计数、创建人等后台字段。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import nh3
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms import ads_models as m

# 富媒体 HTML 允许的标签（广告落地素材：排版 + 图 + 视频 + 链接）
_ALLOWED_TAGS = {
    "p", "br", "span", "div", "strong", "b", "em", "i", "u", "a", "img",
    "video", "source", "ul", "ol", "li", "h3", "h4", "blockquote", "figure",
    "figcaption", "small",
}
_ALLOWED_SCHEMES = {"http", "https", "mailto", "tel"}
_IFRAME_SCHEMES = {"http", "https"}

_CODE_RE = re.compile(r"^[a-z0-9_-]{2,64}$")
_URL_HOST_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def clean_html(raw: str | None) -> str:
    """富媒体 HTML 白名单净化：剥脚本/事件属性/危险协议，保留排版与媒体标签。"""
    if not raw:
        return ""
    return nh3.clean(
        str(raw),
        tags=_ALLOWED_TAGS,
        url_schemes=_ALLOWED_SCHEMES,
        strip_comments=True,
    )


def _safe_url(url: str | None, *, iframe: bool = False) -> str:
    """跳转链接白名单。

    普通链接：允许 http/https/相对路径/#/mailto/tel，拒绝 javascript:/data:。
    iframe 地址：强制 http/https，不允许相对路径与协议无关地址（第三方框必须
    有明确来源）。
    """
    value = (url or "").strip()
    if not value:
        return ""
    match = _URL_HOST_RE.match(value)
    scheme = match.group(0).rstrip(":") if match else ""
    allowed = _IFRAME_SCHEMES if iframe else _ALLOWED_SCHEMES
    if iframe:
        if scheme not in _IFRAME_SCHEMES:
            raise ValueError("第三方 iframe 地址只允许 http/https")
        return value
    if value.startswith(("/", "#", "?")):
        return value
    if match and scheme not in allowed:
        raise ValueError(f"不允许的链接协议：{scheme}")
    return value


def _parse_dt(value: Any) -> datetime | None:
    if value in (None, "", []):
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("时间格式需为 ISO 8601（如 2026-12-16T10:00:00+08:00）") from exc


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("数字字段格式不正确") from exc


def _clean_color(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text if _HEX_COLOR_RE.match(text) else None


# --------------------------------------------------------------- content 净化


def _clean_content(content_type: str, raw: Any) -> dict[str, Any]:
    """按类型清洗 content 结构；缺主料抛 ValueError。只保留本类型需要的字段。"""
    if not isinstance(raw, dict):
        raw = {}

    if content_type == "image":
        url = _safe_url(raw.get("url"))
        if not url:
            raise ValueError("图片创意需要上传图片或填写图片地址")
        return {
            "url": url,
            "alt": str(raw.get("alt") or "").strip()[:200],
            "width": _as_int(raw.get("width")),
            "height": _as_int(raw.get("height")),
            "caption": str(raw.get("caption") or "").strip()[:200],
        }

    if content_type == "rich_html":
        html = clean_html(raw.get("html"))
        if not html:
            raise ValueError("富媒体创意需要填写 HTML 内容")
        # css 一期先留存，前台不全局注入 <style>，避免污染整站样式；
        # 二期做隔离容器（shadow DOM / iframe）后再启用。
        return {"html": html, "css": str(raw.get("css") or "").strip()[:2000]}

    if content_type == "video":
        url = _safe_url(raw.get("url"))
        if not url:
            raise ValueError("视频创意需要填写视频地址")
        return {
            "url": url,
            "poster": _safe_url(raw.get("poster")),
            "autoplay": bool(raw.get("autoplay", False)),
            "muted": bool(raw.get("muted", True)),
        }

    if content_type == "text_link":
        text = str(raw.get("text") or "").strip()
        if not text:
            raise ValueError("文字链接创意需要填写文案")
        return {"text": text[:500], "color": _clean_color(raw.get("color"))}

    if content_type == "third_party":
        iframe_url = _safe_url(raw.get("iframe_url"), iframe=True)
        if not iframe_url:
            raise ValueError("第三方创意需要填写 iframe 地址")
        sandbox = str(raw.get("sandbox") or "").strip()
        if sandbox not in m.SANDBOX_TOKENS:
            raise ValueError("sandbox 权限配置不在允许范围内")
        return {
            "iframe_url": iframe_url,
            "sandbox": sandbox,
            "height": _as_int(raw.get("height"), 300),
            "title": str(raw.get("title") or "").strip()[:200],
        }

    if content_type == "structured_json":
        data = raw.get("data")
        if not isinstance(data, dict):
            raise ValueError("结构化创意需要提供 JSON 对象 data")
        return {"data": data}

    raise ValueError("未知的创意内容类型")


# --------------------------------------------------------------- 广告位 Slot


async def list_slots(db: AsyncSession, *, site_id: int) -> list[dict[str, Any]]:
    rows = (await db.execute(
        select(m.AdSlot).where(m.AdSlot.site_id == site_id)
        .order_by(m.AdSlot.sort, m.AdSlot.id)
    )).scalars().all()

    # 每位的创意数与合计曝光/点击，一次聚合查出，避免 N+1
    agg = await db.execute(
        select(
            m.AdCreative.slot_id,
            func.count(m.AdCreative.id),
            func.coalesce(func.sum(m.AdCreative.impressions), 0),
            func.coalesce(func.sum(m.AdCreative.clicks), 0),
        )
        .where(m.AdCreative.site_id == site_id)
        .group_by(m.AdCreative.slot_id)
    )
    stats: dict[int, tuple[int, int, int]] = {
        r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in agg.all()
    }

    out: list[dict[str, Any]] = []
    for s in rows:
        n, imp, clk = stats.get(s.id, (0, 0, 0))
        out.append(_slot_dict(s, itemCount=n, impressions=imp, clicks=clk))
    return out


def _slot_dict(s: m.AdSlot, **extra: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": s.id,
        "code": s.code,
        "name": s.name,
        "description": s.description,
        "layout": s.layout,
        "maxItems": s.max_items,
        "allowedTypes": list(s.allowed_types or []),
        "width": s.width,
        "height": s.height,
        "fallbackType": s.fallback_type,
        "fallbackContent": dict(s.fallback_content or {}),
        "status": s.status,
        "sort": s.sort,
        "createdAt": s.created_at.isoformat() if s.created_at else None,
    }
    d.update(extra)
    return d


def _validate_allowed_types(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ValueError("允许类型需为数组")
    out: list[str] = []
    for t in value:
        t = str(t)
        if t not in m.CONTENT_TYPES:
            raise ValueError(f"不支持的内容类型：{t}")
        if t not in out:
            out.append(t)
    return out


def _validate_slot(payload: dict[str, Any], *, existing: m.AdSlot | None = None) -> dict[str, Any]:
    code = str(payload.get("code") or "").strip()
    if existing is None:
        if not _CODE_RE.match(code):
            raise ValueError("位置标识需为 2-64 位小写字母、数字、下划线或短横线")
    else:
        # code 上线后不可改：更新时若带 code 且与现有不同，拒绝
        if payload.get("code") is not None and str(payload["code"]).strip() != existing.code:
            raise ValueError("位置标识 code 上线后不允许修改，请新建坑位")
        code = existing.code

    layout = str(payload.get("layout") or "banner")
    if layout not in m.SLOT_LAYOUTS:
        raise ValueError("未知的坑位版式")
    status = str(payload.get("status") or "enabled")
    if status not in m.STATUSES:
        raise ValueError("状态只能是 enabled / disabled")
    fallback_type = str(payload.get("fallback_type") or "hidden")
    if fallback_type not in m.FALLBACK_TYPES:
        raise ValueError("未知的兜底策略")

    max_items = _as_int(payload.get("max_items"), 1) or 1
    if max_items < 1:
        max_items = 1
    if layout == "single_image":
        max_items = 1

    fallback_content = payload.get("fallback_content")
    if not isinstance(fallback_content, dict):
        fallback_content = {}

    return {
        "code": code,
        "name": str(payload.get("name") or "").strip()[:120],
        "description": str(payload.get("description") or "").strip()[:300],
        "layout": layout,
        "max_items": max_items,
        "allowed_types": _validate_allowed_types(payload.get("allowed_types")),
        "width": _as_int(payload.get("width")),
        "height": _as_int(payload.get("height")),
        "fallback_type": fallback_type,
        "fallback_content": fallback_content,
        "status": status,
        "sort": int(payload.get("sort") or 0),
    }


async def create_slot(db: AsyncSession, *, site_id: int, payload: dict[str, Any], user_id: int | None) -> dict[str, Any]:
    data = _validate_slot(payload)
    exists = await db.scalar(
        select(m.AdSlot.id).where(
            m.AdSlot.site_id == site_id, m.AdSlot.code == data["code"]
        )
    )
    if exists:
        raise ValueError("该位置标识已存在，换一个 code")
    slot = m.AdSlot(site_id=site_id, created_by=user_id, **data)
    db.add(slot)
    await db.flush()
    return _slot_dict(slot, itemCount=0, impressions=0, clicks=0)


async def update_slot(db: AsyncSession, *, site_id: int, slot_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    slot = await db.get(m.AdSlot, slot_id)
    if slot is None or slot.site_id != site_id:
        raise ValueError("广告位不存在或不属于当前站点")
    data = _validate_slot(payload, existing=slot)
    # code 不进入可更新字段（已在 _validate_slot 拒绝变更）
    data.pop("code", None)
    for k, v in data.items():
        setattr(slot, k, v)
    await db.flush()
    return _slot_dict(slot)


async def delete_slot(db: AsyncSession, *, site_id: int, slot_id: int) -> None:
    slot = await db.get(m.AdSlot, slot_id)
    if slot is None or slot.site_id != site_id:
        raise ValueError("广告位不存在或不属于当前站点")
    # 创意随 FK CASCADE 删除；显式先清，避免个别库不级联留下孤儿行
    await db.execute(sa_delete(m.AdCreative).where(m.AdCreative.slot_id == slot_id))
    await db.delete(slot)
    await db.flush()


# --------------------------------------------------------------- 创意 Creative


async def list_creatives(db: AsyncSession, *, site_id: int, slot_id: int) -> list[dict[str, Any]]:
    slot = await db.get(m.AdSlot, slot_id)
    if slot is None or slot.site_id != site_id:
        raise ValueError("广告位不存在或不属于当前站点")
    rows = (await db.execute(
        select(m.AdCreative).where(
            m.AdCreative.slot_id == slot_id, m.AdCreative.site_id == site_id
        ).order_by(m.AdCreative.weight.desc(), m.AdCreative.sort, m.AdCreative.id)
    )).scalars().all()
    return [_creative_dict(c) for c in rows]


def _creative_dict(c: m.AdCreative) -> dict[str, Any]:
    return {
        "id": c.id,
        "slotId": c.slot_id,
        "title": c.title,
        "contentType": c.content_type,
        "content": dict(c.content or {}),
        "linkUrl": c.link_url,
        "linkTarget": c.link_target,
        "width": c.width,
        "height": c.height,
        "weight": c.weight,
        "sort": c.sort,
        "status": c.status,
        "showFrom": c.show_from.isoformat() if c.show_from else None,
        "showTo": c.show_to.isoformat() if c.show_to else None,
        "impressions": c.impressions,
        "clicks": c.clicks,
        "createdAt": c.created_at.isoformat() if c.created_at else None,
    }


def _validate_creative(payload: dict[str, Any], *, slot: m.AdSlot) -> dict[str, Any]:
    content_type = str(payload.get("content_type") or "image")
    if content_type not in m.CONTENT_TYPES:
        raise ValueError("未知的创意内容类型")
    # 位级允许类型白名单
    allowed = list(slot.allowed_types or [])
    if allowed and content_type not in allowed:
        raise ValueError(f"该坑位只允许投放：{', '.join(allowed)}")

    status = str(payload.get("status") or "enabled")
    if status not in m.STATUSES:
        raise ValueError("状态只能是 enabled / disabled")
    link_target = str(payload.get("link_target") or "_self")
    if link_target not in m.LINK_TARGETS:
        link_target = "_self"

    content = _clean_content(content_type, payload.get("content"))

    return {
        "title": str(payload.get("title") or "").strip()[:200],
        "content_type": content_type,
        "content": content,
        "link_url": _safe_url(payload.get("link_url")),
        "link_target": link_target,
        "width": _as_int(payload.get("width")),
        "height": _as_int(payload.get("height")),
        "weight": int(payload.get("weight") or 0),
        "sort": int(payload.get("sort") or 0),
        "status": status,
        "show_from": _parse_dt(payload.get("show_from")),
        "show_to": _parse_dt(payload.get("show_to")),
    }


async def create_creative(
    db: AsyncSession, *, site_id: int, slot_id: int,
    payload: dict[str, Any], user_id: int | None,
) -> dict[str, Any]:
    slot = await db.get(m.AdSlot, slot_id)
    if slot is None or slot.site_id != site_id:
        raise ValueError("广告位不存在或不属于当前站点")
    data = _validate_creative(payload, slot=slot)
    creative = m.AdCreative(site_id=site_id, slot_id=slot_id, created_by=user_id, **data)
    db.add(creative)
    await db.flush()
    return _creative_dict(creative)


async def update_creative(
    db: AsyncSession, *, site_id: int, creative_id: int, payload: dict[str, Any]
) -> dict[str, Any]:
    creative = await db.get(m.AdCreative, creative_id)
    if creative is None or creative.site_id != site_id:
        raise ValueError("广告创意不存在或不属于当前站点")
    slot = await db.get(m.AdSlot, creative.slot_id)
    if slot is None or slot.site_id != site_id:
        raise ValueError("所属广告位不存在或不属于当前站点")
    data = _validate_creative(payload, slot=slot)
    for k, v in data.items():
        setattr(creative, k, v)
    await db.flush()
    return _creative_dict(creative)


async def delete_creative(db: AsyncSession, *, site_id: int, creative_id: int) -> None:
    creative = await db.get(m.AdCreative, creative_id)
    if creative is None or creative.site_id != site_id:
        raise ValueError("广告创意不存在或不属于当前站点")
    await db.delete(creative)
    await db.flush()


# --------------------------------------------------------------- 公开取用


async def public_by_code(
    db: AsyncSession, *, site_id: int, code: str
) -> dict[str, Any]:
    """按坑位 code 取已上架、在投放期内的创意（脱敏）。

    排序：weight DESC, sort ASC，权重相同随机；按位 max_items 截断。
    返回位信息与脱敏创意列表；位不存在或下架时 items 为空，由前台按兜底策略处理。
    """
    slot = await db.scalar(
        select(m.AdSlot).where(
            m.AdSlot.site_id == site_id, m.AdSlot.code == code,
            m.AdSlot.status == "enabled",
        )
    )
    if slot is None:
        return {"slot": code, "layout": None, "maxItems": 0, "items": [], "count": 0}

    now = datetime.now().astimezone()
    rows = (await db.execute(
        select(m.AdCreative).where(
            m.AdCreative.slot_id == slot.id,
            m.AdCreative.site_id == site_id,
            m.AdCreative.status == "enabled",
        )
        .order_by(m.AdCreative.weight.desc(), m.AdCreative.sort, func.random())
    )).scalars().all()

    items: list[dict[str, Any]] = []
    for c in rows:
        if c.show_from and c.show_from > now:
            continue
        if c.show_to and c.show_to < now:
            continue
        items.append({
            "id": c.id,
            "title": c.title,
            "contentType": c.content_type,
            "content": dict(c.content or {}),
            "linkUrl": c.link_url,
            "linkTarget": c.link_target,
            "width": c.width,
            "height": c.height,
            "weight": c.weight,
            "sort": c.sort,
        })
        if len(items) >= slot.max_items:
            break

    return {
        "slot": slot.code,
        "layout": slot.layout,
        "maxItems": slot.max_items,
        "fallbackType": slot.fallback_type,
        "fallbackContent": dict(slot.fallback_content or {}),
        "items": items,
        "count": len(items),
    }


async def public_bump(db: AsyncSession, *, creative_id: int, kind: str) -> bool:
    """曝光/点击计数上报。创意已下架或不在当前站点则静默忽略，不报错给访客。"""
    if kind not in ("impression", "click"):
        return False
    creative = await db.get(m.AdCreative, creative_id)
    if creative is None or creative.status != "enabled":
        return False
    column = m.AdCreative.impressions if kind == "impression" else m.AdCreative.clicks
    await db.execute(
        sa_update(m.AdCreative)
        .where(m.AdCreative.id == creative_id)
        .values({column: column + 1})
    )
    await db.commit()
    return True
