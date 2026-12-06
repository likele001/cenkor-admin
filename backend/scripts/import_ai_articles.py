#!/usr/bin/env python3
"""把 AI 工具 / AI 副业首批文章导入 CMS 草稿箱。

数据文件：``backend/content/ai_articles.json``
幂等：按 (site_id, slug) 判断，已存在则跳过，不覆盖线上内容。

用法（在 backend 目录下）：
    python scripts/import_ai_articles.py --dry-run
    python scripts/import_ai_articles.py
    python scripts/import_ai_articles.py --site-id 5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import markdown as md
from sqlalchemy import select

from cenkor_admin.apps.cms.models import ContentType, Entry
from cenkor_admin.core.db import AsyncSessionLocal

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = BACKEND_ROOT / "content" / "ai_articles.json"


async def import_article(db, site_id: int, article: dict, dry: bool) -> str:
    """返回一条人类可读的处理结果。"""
    slug = str(article.get("slug") or "").strip()
    title = str(article.get("title") or "").strip()
    if not slug or not title:
        return "skip: slug/title 缺失"

    ct_key = str(article.get("content_type_key") or "news").strip()
    ct = (
        await db.execute(
            select(ContentType).where(ContentType.key == ct_key, ContentType.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if ct is None:
        return f"skip: 内容类型 {ct_key} 不存在"

    exists = (
        await db.execute(
            select(Entry.id).where(
                Entry.site_id == site_id,
                Entry.slug == slug,
                Entry.deleted_at.is_(None),
            )
        )
    ).scalar()
    if exists:
        return f"skip: slug 已存在（entry {exists}）"

    if dry:
        return f"would insert: {title} [{ct_key}]"

    entry = Entry(
        site_id=site_id,
        content_type_id=ct.id,
        slug=slug,
        title=title,
        # 公开渲染读的是 content["text"]，存 markdown 会渲染成空白
        content={"text": md.markdown(str(article.get("body") or ""), extensions=["extra", "sane_lists"])},
        custom_fields={"social": article.get("social") or {}},
        seo=article.get("seo") or {},
        status="draft",
        origin="admin",
    )
    db.add(entry)
    await db.flush()
    return f"inserted: {title}（entry {entry.id}）"


async def main() -> None:
    parser = argparse.ArgumentParser(description="导入 AI 内容站首批文章为 CMS 草稿")
    parser.add_argument("--file", default=str(DEFAULT_FILE), help="文章 JSON 路径")
    parser.add_argument("--site-id", type=int, default=5, help="目标站点 ID，默认 5（ai工具站）")
    parser.add_argument("--dry-run", action="store_true", help="只打印不写库")
    args = parser.parse_args()

    path = Path(args.file)
    if not path.exists():
        raise SystemExit(f"文件不存在：{path}")

    data = json.loads(path.read_text(encoding="utf-8"))
    articles = data.get("articles") if isinstance(data, dict) else data
    if not isinstance(articles, list) or not articles:
        raise SystemExit("JSON 里没有 articles 数组")

    inserted = skipped = 0
    async with AsyncSessionLocal() as db:
        for i, article in enumerate(articles, 1):
            msg = await import_article(db, args.site_id, article, args.dry_run)
            print(f"[{i:02d}] {msg}")
            if msg.startswith("inserted") or msg.startswith("would insert"):
                inserted += 1
            else:
                skipped += 1
        if not args.dry_run:
            await db.commit()

    mode = "DRY-RUN" if args.dry_run else "DONE"
    print(f"\n{mode}: 可导入 {inserted} 篇，跳过 {skipped} 篇，站点 {args.site_id}")


if __name__ == "__main__":
    asyncio.run(main())
