"""GEO（生成式引擎优化）覆盖度体检。

AI 答案引擎（豆包 / 文心 / 通义 / ChatGPT 等）引用一篇内容，前提是这篇内容
把「一个能被直接复述的答案」写清楚了：一段答案摘要、一组问答对、关键实体。
这个模块不做外部抓取，只盘点站内已发布内容里，哪些已经备齐这些要素、哪些
还空着 —— 相当于给内容库做一次「能不能被 AI 直接拿走」的自检。

口径固定：
- 答案摘要 ``seo.geo.answer``：40 分；
- 问答对 ``seo.geo.faq``：≥2 条满分 30，1 条 15，0 条 0；
- 关键实体 ``seo.geo.entities``：15 分；
- 引用提示 ``seo.geo.citation_hint``：15 分。
分数只用于排序和定位缺口，不代表内容质量。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_GEO_FIELDS = ("答案摘要", "问答对", "关键实体", "引用提示")


def _normalize_faq(geo: dict[str, Any]) -> list[dict[str, Any]]:
    faq = geo.get("faq")
    if not isinstance(faq, list):
        return []
    return [
        f
        for f in faq
        if isinstance(f, dict) and str(f.get("q") or "").strip() and str(f.get("a") or "").strip()
    ]


def _score(geo: dict[str, Any] | None) -> tuple[int, list[str], int]:
    """返回 (完整度 0-100, 缺失要素, 有效问答条数)。"""
    geo = geo or {}
    missing: list[str] = []
    score = 0

    if str(geo.get("answer") or "").strip():
        score += 40
    else:
        missing.append(_GEO_FIELDS[0])

    faq = _normalize_faq(geo)
    if len(faq) >= 2:
        score += 30
    elif len(faq) == 1:
        score += 15
    else:
        missing.append(_GEO_FIELDS[1])

    entities = geo.get("entities")
    if isinstance(entities, list) and entities:
        score += 15
    else:
        missing.append(_GEO_FIELDS[2])

    if str(geo.get("citation_hint") or "").strip():
        score += 15
    else:
        missing.append(_GEO_FIELDS[3])

    return score, missing, len(faq)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() if ts else None


async def geo_health(
    db: AsyncSession,
    *,
    site_id: int,
    limit: int = 50,
) -> dict[str, Any]:
    """汇总覆盖度 + 已配答案卡的完整度明细 + 待补缺口清单。"""

    agg = await db.execute(
        text(
            """
            SELECT
              COUNT(*) AS published,
              COUNT(*) FILTER (WHERE seo->'geo' IS NOT NULL) AS with_geo,
              COUNT(*) FILTER (
                WHERE seo->'geo'->>'answer' IS NOT NULL
                  AND seo->'geo'->>'answer' <> ''
              ) AS with_answer,
              COUNT(*) FILTER (
                WHERE jsonb_array_length(COALESCE(seo->'geo'->'faq', '[]'::jsonb)) >= 2
              ) AS faq_enough,
              COALESCE(SUM(jsonb_array_length(COALESCE(seo->'geo'->'faq', '[]'::jsonb))), 0) AS faq_total,
              COUNT(*) FILTER (
                WHERE seo->'geo'->'entities' IS NOT NULL
                  AND jsonb_array_length(seo->'geo'->'entities') > 0
              ) AS with_entities,
              COUNT(*) FILTER (
                WHERE seo->'geo'->>'citation_hint' IS NOT NULL
                  AND seo->'geo'->>'citation_hint' <> ''
              ) AS with_citation
            FROM cms_entries
            WHERE site_id = :sid AND deleted_at IS NULL AND status = 'published'
            """
        ),
        {"sid": site_id},
    )
    a = agg.mappings().one()
    published = int(a["published"])
    with_geo = int(a["with_geo"])
    faq_total = int(a["faq_total"])

    summary = {
        "published": published,
        "with_geo": with_geo,
        "coverage": round(with_geo / published * 100, 1) if published else 0,
        "faq_total": faq_total,
        "avg_faq": round(faq_total / with_geo, 2) if with_geo else 0,
        "with_answer": int(a["with_answer"]),
        "faq_enough": int(a["faq_enough"]),
        "with_entities": int(a["with_entities"]),
        "with_citation": int(a["with_citation"]),
    }

    # 已配答案卡的条目：算完整度，按分数从低到高排（最该补的排前面）。
    detail_rows = await db.execute(
        text(
            """
            SELECT e.id, e.title, e.slug, e.published_at, e.seo, c.name AS category_name
            FROM cms_entries e
            LEFT JOIN cms_categories c ON c.id = e.category_id
            WHERE e.site_id = :sid AND e.deleted_at IS NULL AND e.status = 'published'
              AND e.seo->'geo' IS NOT NULL
            ORDER BY e.published_at DESC NULLS LAST
            LIMIT :lim
            """
        ),
        {"sid": site_id, "lim": limit},
    )

    entries: list[dict[str, Any]] = []
    scores: list[int] = []
    for r in detail_rows.mappings():
        geo = (r["seo"] or {}).get("geo") if isinstance(r["seo"], dict) else None
        score, missing, faq_count = _score(geo)
        scores.append(score)
        entries.append(
            {
                "entry_id": int(r["id"]),
                "title": r.title or "",
                "slug": r.slug or "",
                "category_name": r.category_name or "",
                "published_at": _iso(r.published_at),
                "score": score,
                "faq_count": faq_count,
                "missing": missing,
            }
        )
    entries.sort(key=lambda x: x["score"])
    summary["score_avg"] = round(sum(scores) / len(scores), 1) if scores else 0

    # 缺口：还没配答案卡的已发布内容，按最近发布取前 N 条。
    gap_rows = await db.execute(
        text(
            """
            SELECT e.id, e.title, e.slug, e.published_at, c.name AS category_name
            FROM cms_entries e
            LEFT JOIN cms_categories c ON c.id = e.category_id
            WHERE e.site_id = :sid AND e.deleted_at IS NULL AND e.status = 'published'
              AND (e.seo->'geo' IS NULL OR e.seo->'geo' = 'null'::jsonb)
            ORDER BY e.published_at DESC NULLS LAST
            LIMIT :lim
            """
        ),
        {"sid": site_id, "lim": limit},
    )
    gaps = [
        {
            "entry_id": int(r["id"]),
            "title": r.title or "",
            "slug": r.slug or "",
            "category_name": r.category_name or "",
            "published_at": _iso(r.published_at),
        }
        for r in gap_rows.mappings()
    ]

    return {
        "summary": summary,
        "entries": entries,
        "gaps": gaps,
        "field_labels": _GEO_FIELDS,
    }
