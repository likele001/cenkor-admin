"""首页区块配置。

存在 ``cms_site_config`` 的 ``home.blocks`` 键里（JSON 数组），元素形如::

    {"type": "hero", "data": {"title": "...", ...}}

渲染复用 ``apps/builder/renderer.py``：文本转义、链接协议白名单、单块失败
不影响整页，这些约定落地页已经验证过，首页没有理由再写一套。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms import models

KEY = "home.blocks"
MAX_BLOCKS = 20

# 首页允许的区块。刻意不含 html（管理员粘贴的任意 HTML 会绕过主题样式，
# 也可能带脚本）与 form（首页留资表单与 builder 的提交链路耦合）。
ALLOWED: tuple[str, ...] = (
    "hero",
    "features",
    "steps",
    "stats",
    "testimonial",
    "faq",
    "cta",
    "text",
    "image",
    "list",
)


def normalize(blocks: Any) -> list[dict[str, Any]]:
    """只保留已知类型、data 为对象的区块，最多 MAX_BLOCKS 个。

    配置是手工改过的 JSON，坏一项不该让首页 500：丢弃即可。
    """
    if not isinstance(blocks, list):
        return []
    out: list[dict[str, Any]] = []
    for item in blocks[:MAX_BLOCKS]:
        if not isinstance(item, dict):
            continue
        btype = str(item.get("type") or "")
        if btype not in ALLOWED:
            continue
        data = item.get("data")
        out.append({"type": btype, "data": data if isinstance(data, dict) else {}})
    return out


async def load(db: AsyncSession, site_id: int) -> list[dict[str, Any]]:
    row = await db.get(models.SiteConfig, (site_id, KEY))
    return normalize(row.value if row is not None else [])


async def save(db: AsyncSession, site_id: int, blocks: Any) -> list[dict[str, Any]]:
    clean = normalize(blocks)
    row = await db.get(models.SiteConfig, (site_id, KEY))
    if row is None:
        row = models.SiteConfig(
            site_id=site_id,
            key=KEY,
            value=clean,
            description="首页区块（可视化装修）",
        )
        db.add(row)
    else:
        row.value = clean
    await db.commit()
    return clean


def defaults(site_name: str, site_desc: str = "") -> list[dict[str, Any]]:
    """首次进入装修页 / 点「恢复默认」时的初始区块。"""
    name = (site_name or "").strip() or "Cenkor"
    return [
        {
            "type": "hero",
            "data": {
                "eyebrow": name,
                "title": (site_desc or "").strip() or f"欢迎来到 {name}",
                "subtitle": "",
                "bullets": [],
                "primary": {"label": "浏览内容", "href": "/article/"},
                "secondary": {"label": "联系我们", "href": "/p/contact"},
            },
        },
        {
            "type": "features",
            "data": {
                "title": "我们能做什么",
                "desc": "",
                "items": [
                    {"icon": "✦", "title": "持续更新", "desc": "围绕业务稳定输出高质量内容。"},
                    {"icon": "◎", "title": "结构清晰", "desc": "栏目与标签清楚，读者和搜索引擎都容易理解。"},
                    {"icon": "◇", "title": "多端可读", "desc": "手机与桌面都保持良好的阅读体验。"},
                ],
            },
        },
        {
            "type": "cta",
            "data": {
                "title": "有想法？聊聊看",
                "desc": "",
                "primary": {"label": "联系我们", "href": "/p/contact"},
            },
        },
    ]
