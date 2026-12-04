"""正文目录（TOC）。

从已发布的 ``body_html`` 里提取 h2/h3，补上稳定 id，返回可跳转的目录。
只做这一件事：不重新解析 Markdown、不改正文结构，避免把富文本编辑器
产出的 HTML 弄坏。
"""

from __future__ import annotations

import html
import re

_HEADING = re.compile(r"<(h[23])(\s[^>]*)?>(.*?)</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_ID = re.compile(r'id="([^"]+)"', re.I)


def build_toc(body_html: str, limit: int = 30) -> tuple[str, list[dict[str, object]]]:
    """返回 (补好 id 的 HTML, 目录项)。标题不足两个时目录为空。"""
    if not body_html:
        return body_html, []

    toc: list[dict[str, object]] = []
    used: set[str] = set()

    def repl(match: re.Match[str]) -> str:
        tag = match.group(1).lower()
        attrs = match.group(2) or ""
        inner = match.group(3)
        text = html.unescape(_TAG.sub("", inner)).strip()
        if not text:
            return match.group(0)
        id_match = _ID.search(attrs)
        if id_match:
            hid = id_match.group(1)
            new_attrs = attrs
        else:
            hid = f"h-{len(toc) + 1}"
            n = 2
            while hid in used:
                hid = f"h-{len(toc) + 1}-{n}"
                n += 1
            new_attrs = f'{attrs} id="{hid}"'
        used.add(hid)
        toc.append({"level": int(tag[1]), "id": hid, "text": text[:120]})
        return f"<{tag}{new_attrs}>{inner}</{tag}>"

    new_html = _HEADING.sub(repl, body_html)
    if len(toc) < 2:
        return body_html, []
    return new_html, toc[:limit]
