#!/usr/bin/env python3
"""给 AI 文章生成配图、上传对象存储并写回 CMS 草稿。

每篇生成两张图：
- 封面（1200x675，标题 + 分类标签）
- 要点卡（1200x800，取正文前 3 个二级标题）

图片写入 cms_media（site_id 默认 5），正文转 HTML 存到 content["text"]，
封面同时写入 seo.og_image。已配图的草稿会跳过，避免重复生成。

用法（在 backend 目录下）：
    python scripts/illustrate_ai_articles.py --dry-run
    python scripts/illustrate_ai_articles.py
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import markdown as md
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from cenkor_admin.apps.cms.ai.illustration import public_media_url
from cenkor_admin.apps.cms.models import Entry, Media
from cenkor_admin.core.db import AsyncSessionLocal
from cenkor_admin.core.storage import s3

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = BACKEND_ROOT / "content" / "ai_articles.json"
FONT_PATH = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
W, H = 1200, 675
PW, PH = 1200, 800

BG_TOP = (15, 23, 42)
BG_BOTTOM = (6, 78, 84)
ACCENT = (45, 212, 191)
MUTED = (203, 213, 225)


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def _gradient(width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (width, height), top)
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(1, height - 1)
        color = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    return img


def _wrap(text: str, per_line: int) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    return [text[i:i + per_line] for i in range(0, len(text), per_line)] or [""]


def _cover(title: str, index: int) -> bytes:
    img = _gradient(W, H, BG_TOP, BG_BOTTOM)
    d = ImageDraw.Draw(img)

    # 装饰圆
    d.ellipse([W - 340, -160, W + 160, 340], outline=(30, 64, 90), width=2)
    d.ellipse([W - 260, -80, W + 80, 260], outline=(30, 64, 90), width=2)

    d.text((72, 64), "AI 工具 · 副业实战", font=_font(28), fill=ACCENT)
    d.text((72, 112), f"{index:02d}", font=_font(90), fill=(30, 41, 59))

    y = 250
    for line in _wrap(title, 15)[:3]:
        d.text((72, y), line, font=_font(64), fill=(248, 250, 252))
        y += 88

    d.line([(72, H - 118), (W - 72, H - 118)], fill=(51, 65, 85), width=2)
    d.text((72, H - 88), "aitool.mes.cenkor.cn", font=_font(26), fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _points(title: str, body: str) -> bytes:
    heads = [
        re.sub(r"^#+\s*", "", ln).strip()
        for ln in body.splitlines()
        if ln.startswith("## ")
    ][:3]
    while len(heads) < 3:
        heads.append("实操步骤与避坑提醒")

    img = _gradient(PW, PH, (2, 6, 23), (15, 23, 42))
    d = ImageDraw.Draw(img)
    d.text((80, 64), "3 个关键点", font=_font(34), fill=ACCENT)
    d.text((80, 118), title[:26], font=_font(46), fill=(248, 250, 252))

    y = 240
    for i, head in enumerate(heads, 1):
        d.rounded_rectangle([80, y, PW - 80, y + 140], radius=18, fill=(30, 41, 59))
        d.text((112, y + 34), f"{i:02d}", font=_font(40), fill=ACCENT)
        for j, line in enumerate(_wrap(head, 22)[:2]):
            d.text((200, y + 30 + j * 46), line, font=_font(36), fill=(241, 245, 249))
        y += 172

    d.text((80, PH - 72), "完整文章见站内 · aitool.mes.cenkor.cn", font=_font(26), fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def _upload(db, data: bytes, alt: str, site_id: int, width: int, height: int) -> str:
    bucket = await s3.public_bucket()
    await s3.ensure_bucket(bucket)
    key = f"{datetime.now(UTC).strftime('%Y/%m')}/{uuid.uuid4().hex}.png"
    await s3.upload_fileobj(bucket, key, io.BytesIO(data), "image/png")
    try:
        url = await s3.public_url(bucket, key)
    except Exception:
        url = f"/{bucket}/{key}"
    media = Media(
        site_id=site_id, bucket=bucket, key=key, url=url, mime="image/png",
        size=len(data), width=width, height=height, alt=alt[:200],
    )
    db.add(media)
    await db.flush()
    return public_media_url(media)


def _inject(body: str, cover_url: str, points_url: str) -> str:
    """封面放开头，要点卡插在最后一个二级标题之前。"""
    body = f"![封面]({cover_url})\n\n{body.strip()}"
    idx = body.rfind("\n## ")
    if idx > 0:
        body = body[:idx] + f"\n\n![要点卡]({points_url})\n" + body[idx:]
    else:
        body += f"\n\n![要点卡]({points_url})"
    return body


async def main() -> None:
    parser = argparse.ArgumentParser(description="为 AI 文章生成配图并写回草稿")
    parser.add_argument("--file", default=str(DEFAULT_FILE))
    parser.add_argument("--site-id", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    articles = data.get("articles") if isinstance(data, dict) else data
    if not articles:
        raise SystemExit("JSON 里没有 articles")

    ok = skipped = failed = 0
    async with AsyncSessionLocal() as db:
        for i, a in enumerate(articles, 1):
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
                print(f"[{i:02d}] skip: 草稿不存在 {a['slug']}")
                skipped += 1
                continue
            if (entry.seo or {}).get("og_image"):
                print(f"[{i:02d}] skip: 已有配图 {a['slug']}")
                skipped += 1
                continue

            cover = _cover(a["title"], i)
            points = _points(a["title"], a["body"])
            if args.dry_run:
                print(f"[{i:02d}] would upload 2 images & update: {a['title']}")
                ok += 1
                continue

            try:
                cover_url = await _upload(db, cover, f"{a['title']} 封面", args.site_id, W, H)
                points_url = await _upload(db, points, f"{a['title']} 要点卡", args.site_id, PW, PH)
                body = _inject(a["body"], cover_url, points_url)
                entry.content = {"text": md.markdown(body, extensions=["extra", "sane_lists"])}
                seo = dict(entry.seo or {})
                seo["og_image"] = cover_url
                entry.seo = seo
                await db.commit()
                print(f"[{i:02d}] ok: {a['title']}")
                ok += 1
            except Exception as exc:
                await db.rollback()
                print(f"[{i:02d}] failed: {a['slug']} -> {exc}")
                failed += 1

    mode = "DRY-RUN" if args.dry_run else "DONE"
    print(f"\n{mode}: ok={ok} skipped={skipped} failed={failed}")


if __name__ == "__main__":
    asyncio.run(main())
