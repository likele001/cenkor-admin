"""正文级站内内链：基于共现中文关键词，在 HTML 纯文本段落中自然插入站内链接。

设计约束：
- 只链同站、已发布内容（相对路径跨域名会 404，且跨站无 SEO 价值）
- 锚文本必须是正文里真实出现的中文短语，不改写句子
- 只处理 <p>/<li>/<div> 的直接文本节点，跳过标题/代码块/已有链接/强调标签
- 每篇最多 3 条，每段最多 1 条，同一目标不重复
"""
from __future__ import annotations

import re
from html import escape
from typing import Any

_TOKEN = re.compile(r"(<[^>]+>)")
_TAG = re.compile(r"^<\s*(/?)\s*([a-zA-Z0-9-]+)")
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}
_BLOCK = {"p", "li", "div", "section", "article"}
_SKIP = {
    "a", "code", "pre", "script", "style", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "figcaption", "table", "thead", "tbody", "tr", "th", "td",
    "strong", "b", "em", "i", "span",
}
_ZH = re.compile(r"[\u4e00-\u9fff]")
_STOP = {
    "我们", "他们", "这个", "那个", "可以", "已经", "就是", "不是", "什么", "怎么",
    "一个", "一些", "这些", "那些", "因为", "所以", "但是", "如果", "虽然", "同时",
    "目前", "今天", "今年", "记者", "表示", "指出", "认为", "相关", "方面", "问题",
    "情况", "工作", "开始", "进行", "通过", "以及", "或者", "还有", "需要", "可能",
}
_EDGE_BAD = set("的了和与在是把被对从向为之而都也就都会要着过这那其并等及或但若则于以吗呢吧啊")


def _natural(term: str) -> bool:
    return bool(term) and term[0] not in _EDGE_BAD and term[-1] not in _EDGE_BAD
_GENERIC = {
    "人工智能", "未来发展", "数据分析", "技术应用", "行业发展", "市场规模",
    "企业通过", "我们可以", "需要注意", "实际应用", "相关技术", "不断提升",
    "重要组成", "主要内容", "基本情况", "发布时间", "记者了解", "专家表示",
}


def zh_terms(text: str, *, min_len: int = 3, max_len: int = 12) -> list[str]:
    """从标题/标签/关键词中提取中文短语。"""
    if not text:
        return []
    out: list[str] = []
    for seg in re.split(r"[^\u4e00-\u9fff]+", str(text)):
        seg = seg.strip()
        if min_len <= len(seg) <= max_len and _ZH.fullmatch(seg) is not None:
            if seg not in _STOP and seg not in out:
                out.append(seg)
        elif len(seg) > max_len:
            # 长中文串按 4~8 字滑窗，控制候选数量
            for size in (8, 6, 4):
                for i in range(0, len(seg) - size + 1, 2):
                    sub = seg[i:i + size]
                    if sub not in _STOP and sub not in out:
                        out.append(sub)
            if len(out) > 40:
                break
    return out[:40]


def plain_text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def _allowed(stack: list[str]) -> bool:
    return any(t in _BLOCK for t in stack) and not any(t in _SKIP for t in stack)


def inject_anchors(
    html: str,
    proposals: list[dict[str, Any]],
    *,
    max_links: int = 3,
) -> tuple[str, list[dict[str, Any]]]:
    """把 proposals 插入 HTML 正文，返回 (新HTML, 实际插入记录)。

    proposal: {anchor_text, url, target_entry_id, score}
    """
    if not html or not proposals:
        return html or "", []
    used_targets: set[int] = set()
    used_anchors: set[str] = set()
    inserted: list[dict[str, Any]] = []

    # 按 score 降序，同分时锚文本长的优先（更具体）
    ordered = sorted(proposals, key=lambda p: (p.get("score", 0), len(p.get("anchor_text", ""))), reverse=True)
    stack: list[str] = []
    parts: list[str] = []

    for tok in _TOKEN.split(html):
        if tok.startswith("<"):
            m = _TAG.match(tok)
            if m:
                closing, tag = m.group(1), m.group(2).lower()
                if closing:
                    for i in range(len(stack) - 1, -1, -1):
                        if stack[i] == tag:
                            del stack[i:]
                            break
                elif tag not in _VOID:
                    stack.append(tag)
            parts.append(tok)
            continue

        if not _allowed(stack) or len(inserted) >= max_links or not tok.strip():
            parts.append(tok)
            continue

        # 每段最多插 1 条；从优先级最高的未用提案里找第一个出现在该段的锚文本
        text = tok
        for idx, p in enumerate(ordered):
            if len(inserted) >= max_links:
                break
            anchor = str(p.get("anchor_text") or "").strip()
            tid = p.get("target_entry_id")
            url = str(p.get("url") or "").strip()
            if not anchor or not url or not tid:
                continue
            if tid in used_targets or anchor in used_anchors:
                continue
            if len(anchor) < 3 or len(anchor) > 12 or not _ZH.search(anchor):
                continue
            pos = text.find(anchor)
            if pos < 0:
                continue
            before = text[max(0, pos - 28):pos]
            after = text[pos + len(anchor):pos + len(anchor) + 28]
            new_link = f'<a href="{escape(url, quote=True)}">{escape(anchor)}</a>'
            text = text[:pos] + new_link + text[pos + len(anchor):]
            used_targets.add(tid)
            used_anchors.add(anchor)
            inserted.append({
                "target_entry_id": tid,
                "anchor_text": anchor,
                "url": url,
                "insert_after": (before + anchor + after).strip()[:120],
                "score": p.get("score", 0),
            })
            break
        parts.append(text)

    return "".join(parts), inserted


async def auto_inject_links(
    session,
    *,
    site_id: int,
    title: str,
    body_html: str,
    seo_keywords: list[str] | None = None,
    content_type_id: int | None = None,
    max_links: int = 3,
) -> tuple[str, list[dict[str, Any]]]:
    """新内容落库前自动插入站内正文内链（同站已发布文章，主题词共现）。

    与存量回填同源：正文 3~6 字中文 n-gram 召回 + 候选文章标签/SEO/标题短语作锚文本。
    全程兜底：任何查询/插入失败都不应阻断主流程，由调用方 try/except 包住。
    """
    import collections
    import json
    import math

    from sqlalchemy import select

    from cenkor_admin.apps.cms import models, url_resolver

    if not body_html:
        return body_html, []

    rows = (
        await session.execute(
            select(
                models.Entry.id, models.Entry.title, models.Entry.slug,
                models.Entry.url_path, models.Entry.category_id,
                models.Entry.published_at, models.Entry.content_type_id,
                models.Entry.seo,
            )
            .where(
                models.Entry.site_id == site_id,
                models.Entry.status == "published",
                models.Entry.deleted_at.is_(None),
            )
            .order_by(models.Entry.id.desc())
            .limit(1200)
        )
    ).all()
    if not rows:
        return body_html, []

    ids = [r[0] for r in rows]
    tag_rows = (
        await session.execute(
            select(models.ContentTag.content_id, models.ContentTag.content_type_id, models.Tag.name)
            .join(models.Tag, models.Tag.id == models.ContentTag.tag_id)
            .where(
                models.ContentTag.content_id.in_(ids),
                models.Tag.name.op("~")(r"[\u4e00-\u9fff]"),
            )
        )
    ).all()
    tags = collections.defaultdict(list)
    for cid, ctid, name in tag_rows:
        tags[(cid, ctid)].append(name)

    my_plain = plain_text(body_html)
    my_grams: set[str] = set()
    for seg in re.findall(r"[\u4e00-\u9fff]{3,}", my_plain):
        if len(seg) > 600:
            continue
        for size in (6, 5, 4, 3):
            for i in range(0, len(seg) - size + 1):
                g = seg[i:i + size]
                if g not in _GENERIC:
                    my_grams.add(g)
        if len(my_grams) >= 1200:
            break

    def _whole(text: str) -> list[str]:
        out: list[str] = []
        for seg in re.findall(r"[\u4e00-\u9fff]+", text or ""):
            if 3 <= len(seg) <= 12 and _natural(seg) and seg not in _GENERIC and seg not in out:
                out.append(seg)
        return out

    my_keys: list[str] = []
    for kw in list(seo_keywords or []):
        for t in _whole(str(kw)):
            if t not in my_keys:
                my_keys.append(t)
    for t in _whole(title):
        if t not in my_keys:
            my_keys.append(t)

    key_map: dict[int, list[str]] = {}
    for r in rows:
        eid, rtitle, _slug, _up, _cat, _pub, rctid, rseo = r
        words: list[str] = []
        for t in tags.get((eid, rctid), []):
            for w in _whole(t):
                if w not in words:
                    words.append(w)
        rseo = rseo or {}
        if isinstance(rseo, str):
            rseo = json.loads(rseo)
        for kw in (rseo.get("keywords") or []):
            for w in _whole(str(kw)):
                if w not in words:
                    words.append(w)
        for w in _whole(rtitle):
            if w not in words:
                words.append(w)
        key_map[eid] = words[:40]

    df = collections.Counter()
    for words in key_map.values():
        for w in set(words):
            df[w] += 1
    idf = {w: math.log(1 + len(rows) / max(1, n)) for w, n in df.items()}
    cap = max(4, int(len(rows) * 0.12))

    posting = collections.defaultdict(list)
    for eid, words in key_map.items():
        for w in set(words):
            if 2 <= df[w] <= cap:
                posting[w].append(eid)

    cand_score: collections.Counter[int] = collections.Counter()
    shared: dict[int, set[str]] = collections.defaultdict(set)
    for w in my_grams:
        if 2 <= df[w] <= cap:
            weight = idf[w] * (2.0 if w in my_keys else 1.0)
            for eid in posting[w]:
                cand_score[eid] += weight
                shared[eid].add(w)

    if not cand_score:
        return body_html, []

    rules = await url_resolver.load_rules(session, site_id)
    ct_keys = {
        r[0]: r[1]
        for r in (await session.execute(select(models.ContentType.id, models.ContentType.key))).all()
    }
    cat_chain = await url_resolver.category_chains(session, site_id)
    row_by_id = {r[0]: r for r in rows}

    proposals: list[dict[str, Any]] = []
    for tid, score in cand_score.most_common(30):
        r = row_by_id[tid]
        eid, rtitle, slug, url_path, cat_id, pub, rctid, _rseo = r
        pool = sorted(shared[tid], key=lambda t: (len(t), idf.get(t, 1.0)), reverse=True)
        anchor = None
        for w in pool:
            if 3 <= len(w) <= 10 and w in my_plain and w not in _STOP and _natural(w):
                anchor = w
                break
        if not anchor:
            continue
        chain = cat_chain.get(cat_id) if cat_id else None
        url = url_resolver.detail_url(
            rules,
            ct_keys.get(rctid or content_type_id, "article"),
            slug=slug, entry_id=eid, catdir=chain,
            category_id=cat_id, published=pub, url_path=url_path,
        )
        proposals.append({
            "anchor_text": anchor,
            "url": url,
            "target_entry_id": eid,
            "score": score + len(anchor),
        })
        if len(proposals) >= 20:
            break

    return inject_anchors(body_html, proposals, max_links=max_links)
