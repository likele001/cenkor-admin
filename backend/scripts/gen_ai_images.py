#!/usr/bin/env python3
"""用已配置的生图模型重新生成文章配图，替换模板图。

每篇生成两张：头图（og_image）+ 正文配图，均为 1024 方图（与当前
image 能力默认尺寸一致）。正文按 JSON 里的 markdown 重新转 HTML 写入。

用法（在 backend 目录下）：
    python scripts/gen_ai_images.py --limit 5
    python scripts/gen_ai_images.py --only ai-writing-tools-2026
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

from cenkor_admin.apps.cms.ai import illustration, registry
from cenkor_admin.apps.cms.models import Entry
from cenkor_admin.core.db import AsyncSessionLocal

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = BACKEND_ROOT / "content" / "ai_articles.json"


def _inject(body: str, cover: str, inline: str) -> str:
    body = f"![封面]({cover})\n\n{body.strip()}"
    idx = body.rfind("\n## ")
    if idx > 0:
        return body[:idx] + f"\n\n![配图]({inline})\n" + body[idx:]
    return body + f"\n\n![配图]({inline})"


async def main() -> None:
    parser = argparse.ArgumentParser(description="用生图模型生成文章配图")
    parser.add_argument("--file", default=str(DEFAULT_FILE))
    parser.add_argument("--site-id", type=int, default=5)
    parser.add_argument("--only", default="", help="逗号分隔的 slug")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    items = data.get("articles") if isinstance(data, dict) else data
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        items = [a for a in items if a["slug"] in wanted]
    if args.limit:
        items = items[: args.limit]

    ok = failed = 0
    async with AsyncSessionLocal() as db:
        # 脚本没有走应用启动流程，必须手动把后台 AI 配置加载进内存缓存
        await registry.load(db, force=True)
        if not registry.available_capabilities():
            raise SystemExit("没有可用的 AI 能力，请先在后台绑定服务商")
        print("capabilities", sorted(registry.available_capabilities()))
        for i, a in enumerate(items, 1):
            entry = (
                await db.execute(
                    select(Entry).where(
                        Entry.site_id == args.site_id,
                        Entry.slug == a["slug"],
                        Entry.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if entry is None:
                print(f"[{i:02d}] skip: 找不到 {a['slug']}")
                continue
            try:
                cover = await illustration.generate_for_entry(
                    db, entry,
                    hint="文章头图，主题明确，构图干净，适合作为封面，不要文字",
                    style="flat", aspect="square", apply="none",
                )
                inline = await illustration.generate_for_entry(
                    db, entry,
                    hint="正文配图，用信息图式插画解释文章核心概念，不要文字",
                    style="render", aspect="square", apply="none",
                )
                body = _inject(a["body"], cover["public_url"], inline["public_url"])
                entry.content = {"text": md.markdown(body, extensions=["extra", "sane_lists"])}
                seo = dict(entry.seo or {})
                seo["og_image"] = cover["public_url"]
                entry.seo = seo
                await db.commit()
                print(f"[{i:02d}] ok: {a['slug']} cover={cover['media_id']} inline={inline['media_id']}")
                ok += 1
            except Exception as exc:
                await db.rollback()
                print(f"[{i:02d}] failed: {a['slug']} -> {str(exc)[:200]}")
                failed += 1

    print(f"\nDONE: ok={ok} failed={failed}")


if __name__ == "__main__":
    asyncio.run(main())
