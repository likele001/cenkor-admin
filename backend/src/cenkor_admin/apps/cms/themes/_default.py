"""官方主题 · Default —— 通用内容主题。

这是所有主题的**基线**：任何主题只覆盖想改的文件，其余自动回落到这里
（``render._make_resolver`` 的回落链是「磁盘 → DB → 内置本主题 → 内置 default」）。
所以官方主题模块只需要写差异部分，改了 default 的某个 partial，
其余主题立刻跟着变 —— 不必逐份同步。

设置项通过覆盖 CSS 变量生效（见 ``LAYOUT`` 里的第二个 ``<style>``），
样式表本身是纯 CSS 不经过 Jinja，作者不用在每个色值上写一遍 if。
"""

from __future__ import annotations

from typing import Any

__all__ = ["FILES", "MANIFEST", "MANIFEST_JSON"]

MANIFEST_JSON = """{
  "schema_version": 1,
  "key": "default",
  "name": "Default",
  "version": "1.1.0",
  "description": "通用内容主题：文章 / 新闻 / 产品详情 + 列表 + 分页。稳、快、结构化，对 AI 检索友好。",
  "author": { "name": "Cenkor", "url": "https://cenkor.com" },
  "license": "MIT",
  "icon": "\U0001F4C4",
  "tags": ["blog", "content", "minimal", "responsive"],
  "requires": {
    "core_version": ">=0.5.16",
    "asset_kinds": ["css"]
  },
  "settings": [
    { "key": "brand_color", "type": "color", "label": "品牌主色", "default": "#2563eb", "group": "配色" },
    { "key": "content_width", "type": "range", "label": "内容宽度", "default": 880, "minimum": 640, "maximum": 1200, "step": 20, "help": "单位 px，正文栏的最大宽度", "group": "布局" },
    { "key": "radius", "type": "range", "label": "圆角", "default": 12, "minimum": 0, "maximum": 24, "step": 2, "help": "卡片与图片的圆角半径", "group": "布局" },
    { "key": "font_scale", "type": "select", "label": "正文字号", "options": ["compact", "normal", "large"], "default": "normal", "help": "长文居多选 compact，以图为主选 large", "group": "排版" },
    { "key": "show_footer_note", "type": "bool", "label": "显示页脚 AI 检索提示", "default": true, "help": "页脚那句“内容可被 AI 助手检索与引用”", "group": "页脚" }
  ],
  "changelog": "1.1.0 加入 theme.json 与可配置项（主色 / 宽度 / 圆角 / 字号）",
  "files": [
    "layout.html", "list.html", "detail.html", "page.html", "404.html",
    "partials/meta.html", "partials/header.html", "partials/footer.html",
    "partials/card.html", "partials/pagination.html",
    "macros/ui.html", "assets/style.css"
  ]
}
"""

MANIFEST: dict[str, Any] = __import__("json").loads(MANIFEST_JSON)


# ---------------------------------------------------------------- 通用布局

LAYOUT = """<!DOCTYPE html>
<html lang="{{ (site.locale or 'zh-CN') }}" data-font="{{ theme.font_scale }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{% block title %}{{ page.full_title }}{% endblock %}</title>
<meta name="description" content="{{ page.description }}">
<link rel="canonical" href="{{ page.canonical }}">
<link rel="alternate" type="application/rss+xml" title="{{ page.og.site_name }}" href="{{ base_url }}/rss.xml">
{% include "partials/meta.html" %}
{% if page.pagination and page.pagination.prev_url %}<link rel="prev" href="{{ page.pagination.prev_url }}">
{% endif %}{% if page.pagination and page.pagination.next_url %}<link rel="next" href="{{ page.pagination.next_url }}">
{% endif %}{% block head %}{% endblock %}
<style>{{ theme_css|safe }}</style>
{# 主题设置靠覆盖 CSS 变量生效 —— 样式表是纯 CSS 不经过 Jinja，
   这样作者不用在每个色值上写一遍 if #}
<style>:root{--brand:{{ theme.brand_color }};--maxw:{{ theme.content_width }}px;--radius:{{ theme.radius }}px}</style>
{% if is_home and page.home_blocks_css %}<style>{{ page.home_blocks_css|safe }}</style>{% endif %}
</head>
<body>
{% include "partials/header.html" %}
<main class="container">
{% block content %}{% endblock %}
</main>
{% include "partials/footer.html" %}
</body>
</html>
"""

META_PARTIAL = """{% if page.keywords %}<meta name="keywords" content="{{ page.keywords }}">
{% endif %}<meta property="og:type" content="{{ page.og.type }}">
<meta property="og:site_name" content="{{ page.og.site_name }}">
<meta property="og:title" content="{{ page.og.title }}">
<meta property="og:description" content="{{ page.og.description }}">
<meta property="og:url" content="{{ page.og.url }}">
{% if page.og.image %}<meta property="og:image" content="{{ page.og.image }}">
<meta name="twitter:image" content="{{ page.og.image }}">
{% endif %}{% if page.og.video %}<meta property="og:video" content="{{ page.og.video }}">
<meta property="og:video:type" content="video/mp4">
<meta property="og:video:width" content="1280">
<meta property="og:video:height" content="720">
{% endif %}<meta name="twitter:card" content="{% if page.og.image %}summary_large_image{% else %}summary{% endif %}">
{% if page.published_at %}<meta property="article:published_time" content="{{ page.published_at }}">
{% endif %}{% if page.updated_at %}<meta property="article:modified_time" content="{{ page.updated_at }}">
{% endif %}{% if languages|length > 1 %}{% for l in languages %}<link rel="alternate" hreflang="{{ l.code }}" href="{{ page.canonical }}?lang={{ l.code }}">
{% endfor %}<link rel="alternate" hreflang="x-default" href="{{ page.canonical }}">
{% endif %}{% if page.json_ld %}<script type="application/ld+json">{{ page.json_ld|safe }}</script>
{% endif %}{% if page.json_ld_breadcrumb %}<script type="application/ld+json">{{ page.json_ld_breadcrumb|safe }}</script>
{% endif %}"""

HEADER_PARTIAL = """<header class="site-header">
  <div class="container header-inner">
    <a class="brand" href="{{ url('home') }}">{{ (site['brand.name'] or site.name or 'Cenkor') }}</a>
    <input type="checkbox" id="nav-toggle" class="nav-toggle">
    <label for="nav-toggle" class="nav-burger" aria-label="菜单">☰</label>
    <nav class="nav">
      {% for item in nav('main') %}
      <a href="{{ item.url }}" target="{{ item.target }}">{{ item.label }}</a>
      {% endfor %}
      <a href="{{ url('search') }}">搜索</a>
      <a href="/login">登录</a>
      <a href="/account">会员中心</a>
      {% if languages|length > 1 %}<span class="langs">{% for l in languages %}<a href="?lang={{ l.code }}">{{ l.name }}</a>{% endfor %}</span>{% endif %}
    </nav>
  </div>
</header>
"""

FOOTER_PARTIAL = """<footer class="site-footer">
  <div class="container footer-inner">
    <p>{{ (site['brand.name'] or site.name or 'Cenkor') }}{% if site['brand.description'] %} · {{ site['brand.description'] }}{% endif %}</p>
    <p class="muted">
      {% for item in nav('footer') %}<a href="{{ item.url }}">{{ item.label }}</a> · {% endfor %}
      <a href="{{ url('home') }}">首页</a>
      · <a href="{{ base_url }}/llms.txt">llms.txt</a>
      · <a href="{{ base_url }}/sitemap.xml">sitemap</a>
    </p>
    {% if theme.show_footer_note %}<p class="muted small">内容可被 AI 助手检索与引用</p>{% endif %}
  </div>
</footer>
"""

BLOCKS_PARTIAL = """{% if is_home and page.home_blocks_html %}
<div class="home-blocks">{{ page.home_blocks_html|safe }}</div>
{% endif %}
"""


CARD_PARTIAL = """<a class="card" href="{{ r.url }}">
  {% if r.cover %}<img class="card-cover" src="{{ r.cover|asset_url }}" alt="{{ r.title }}" loading="lazy">{% endif %}
  <div class="card-body">
    <h3>{{ r.title }}</h3>
    {% if r.excerpt %}<p class="card-desc">{{ r.excerpt }}</p>{% endif %}
    <div class="card-meta">
      {% if r.category %}<span class="chip">{{ r.category.name }}</span>{% endif %}
      {% if r.published_at %}<time datetime="{{ r.published_at }}">{{ r.published_at|date }}</time>{% endif %}
    </div>
  </div>
</a>
"""

PAGINATION_PARTIAL = """{% set pg = page.pagination %}
{% if pg and pg.total_pages > 1 %}
<nav class="pagination" aria-label="分页">
  {% if pg.has_prev %}<a class="page-btn" href="{{ pg.prev_url or ('?page=' ~ pg.prev_page) }}">上一页</a>{% endif %}
  {% for p in (pg.pages or []) %}
    {% if p.current %}<span class="page-btn current">{{ p.n }}</span>
    {% else %}<a class="page-btn" href="{{ p.url or ('?page=' ~ p.n) }}">{{ p.n }}</a>{% endif %}
  {% endfor %}
  {% if pg.has_next %}<a class="page-btn" href="{{ pg.next_url or ('?page=' ~ pg.next_page) }}">下一页</a>{% endif %}
  <span class="page-info">{{ pg.range_start }}–{{ pg.range_end }} / 共 {{ pg.total }} 条</span>
</nav>
{% endif %}
"""

UI_MACROS = """{% macro button(label, href, kind='primary') -%}
<a class="btn btn-{{ kind }}" href="{{ href }}">{{ label }}</a>
{%- endmacro %}

{% macro tag_list(tags) -%}
{% if tags %}<div class="chips">{% for t in tags %}<span class="chip">{{ t }}</span>{% endfor %}</div>{% endif %}
{%- endmacro %}
"""

COMMENTS_PARTIAL = """{% if feature('comments') %}
{% set comment_items = comments(item, 100) %}
<style>
.comments { margin-top: 48px; border-top: 1px solid #e8eaed; padding-top: 28px; }
.comments h2 { font-size: 20px; margin: 0 0 16px; }
.comment-item { padding: 16px 0; border-bottom: 1px solid #e8eaed; }
.comment-item:last-child { border-bottom: none; }
.comment-head { display: flex; align-items: center; gap: 8px; font-size: 13.5px; color: #6b7280; }
.comment-head strong { color: #1a1d23; font-size: 14px; }
.comment-badge { background: #eff4ff; color: #2563eb; border-radius: 999px; padding: 1px 8px; font-size: 12px; }
.comment-text { margin-top: 6px; font-size: 15px; line-height: 1.7; white-space: pre-wrap; word-break: break-word; }
.comment-reply { margin-top: 8px; }
.comment-reply summary { cursor: pointer; color: #2563eb; font-size: 13px; }
.comment-form, .comment-reply form { margin-top: 14px; display: grid; gap: 10px; }
.comment-form input, .comment-form textarea, .comment-reply input, .comment-reply textarea {
  width: 100%; box-sizing: border-box; padding: 9px 12px; border: 1px solid #e8eaed;
  border-radius: 8px; font: inherit; background: #fff; color: #1a1d23; }
.comment-form textarea, .comment-reply textarea { min-height: 96px; resize: vertical; }
.comment-form .btn, .comment-reply .btn { justify-self: start; border: none; cursor: pointer; }
.comment-empty { color: #6b7280; padding: 8px 0 4px; }
.comment-tip { color: #6b7280; font-size: 12.5px; margin-top: 10px; }
</style>
<section class="comments" id="comments">
  <h2>评论{% if comment_items %}（{{ comment_items|length }}）{% endif %}</h2>
  <div class="comment-list">
    {% for c in comment_items %}
    <div class="comment-item" id="comment-{{ c.id }}">
      <div class="comment-head">
        <strong>{{ c.author_name }}</strong>
        {% if c.origin == 'member' %}<span class="comment-badge">会员</span>{% endif %}
        {% if c.created_at %}<time datetime="{{ c.created_at }}">{{ c.created_at|date }}</time>{% endif %}
      </div>
      <div class="comment-text">{{ c.content }}</div>
      <details class="comment-reply">
        <summary>回复</summary>
        <form method="post" action="/api/v1/public/comments/form">
          <input type="hidden" name="content_type_key" value="{{ item.type }}">
          <input type="hidden" name="object_id" value="{{ item.id }}">
          <input type="hidden" name="parent_id" value="{{ c.id }}">
          <input name="author_name" maxlength="80" placeholder="昵称（会员可留空）">
          <textarea name="content" required maxlength="2000" placeholder="回复内容"></textarea>
          <button class="btn btn-primary" type="submit">提交回复</button>
        </form>
      </details>
    </div>
    {% else %}
    <p class="comment-empty">还没有评论，来抢沙发。</p>
    {% endfor %}
  </div>
  <form class="comment-form" method="post" action="/api/v1/public/comments/form">
    <input type="hidden" name="content_type_key" value="{{ item.type }}">
    <input type="hidden" name="object_id" value="{{ item.id }}">
    <input name="author_name" maxlength="80" placeholder="昵称（会员可留空）">
    <textarea name="content" required maxlength="2000" placeholder="写下你的评论…"></textarea>
    <button class="btn btn-primary" type="submit">发表评论</button>
  </form>
  <p class="comment-tip">评论提交后需管理员审核才会公开显示。</p>
</section>
{% endif %}
"""

DETAIL = """{% extends "layout.html" %}
{% block content %}
<article class="post">
  <header class="post-head">
    <h1>{{ item.title }}</h1>
    <div class="post-meta">
      {% if item.category %}<a class="chip" href="{{ item.category.url }}">{{ item.category.name }}</a>{% endif %}
      {% if item.published_at %}<time datetime="{{ item.published_at }}">{{ item.published_at|date }}</time>{% endif %}
      {% if item.view_count %}<span class="muted">{{ item.view_count }} 次阅读</span>{% endif %}
      {% if item.ai_generated %}<span class="badge">AI 辅助生成 · 已人工审核</span>{% endif %}
    </div>
  </header>
  {% if item.cover %}<img class="post-cover" src="{{ item.cover|asset_url }}" alt="{{ item.title }}">{% endif %}
  {% if item.toc and item.toc|length >= 3 %}
  <nav class="toc">
    <strong>目录</strong>
    <ul>
      {% for h in item.toc %}<li class="toc-l{{ h.level }}"><a href="#{{ h.id }}">{{ h.text }}</a></li>{% endfor %}
    </ul>
  </nav>
  {% endif %}
  <div class="post-body">{{ item.body_html|safe }}</div>
  {% if item.tags %}<div class="chips">{% for t in item.tags %}<a class="chip" href="{{ tag_url(t) }}">{{ t }}</a>{% endfor %}</div>{% endif %}
</article>

{% include "partials/comments.html" %}

{% set rel = related(item, 3) %}
{% if rel %}
<section class="section">
  <h2 class="section-title">相关阅读</h2>
  <div class="cards">
    {% for r in rel %}{% include "partials/card.html" %}{% endfor %}
  </div>
</section>
{% endif %}
{% endblock %}
"""

LIST = """{% extends "layout.html" %}
{% block content %}
{% include "partials/blocks.html" %}
<section class="section">
  {% if page.kind == 'home' and page.home_blocks_html %}<h2 class="section-title">最新内容</h2>{% endif %}
  {% if page.kind != 'home' %}<h1 class="section-title">{{ page.title }}</h1>{% endif %}
  {% if page.description %}<p class="section-desc">{{ page.description }}</p>{% endif %}
  <div class="cards">
    {% for r in items %}
      {% include "partials/card.html" %}
    {% else %}
      <p class="empty">暂无内容</p>
    {% endfor %}
  </div>
  {% include "partials/pagination.html" %}
</section>
{% endblock %}
"""

PAGE = """{% extends "layout.html" %}
{% block content %}
<article class="post">
  <h1>{{ item.title }}</h1>
  <div class="post-body">{{ item.body_html|safe }}</div>
</article>
{% endblock %}
"""

NOT_FOUND = """<!DOCTYPE html>
<html lang="{{ (site.locale or 'zh-CN') }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>页面不存在 · {{ page.og.site_name }}</title>
<meta name="robots" content="noindex">
<style>{{ theme_css|safe }}</style>
</head>
<body>
{% include "partials/header.html" %}
<main class="container">
  <div class="notfound">
    <h1>404</h1>
    <p>页面不存在或已下线。</p>
    <p><a class="btn btn-primary" href="{{ url('home') }}">返回首页</a></p>
  </div>
</main>
{% include "partials/footer.html" %}
</body>
</html>
"""

STYLE_CSS = """*, *::before, *::after { box-sizing: border-box; }
:root {
  --bg: #ffffff;
  --fg: #1a1d23;
  --muted: #6b7280;
  --line: #e8eaed;
  --brand: #2563eb;
  --brand-soft: #eff4ff;
  --radius: 12px;
  --maxw: 880px;
}
html { -webkit-text-size-adjust: 100%; }
html[data-font="compact"] { font-size: 15px; }
html[data-font="large"] { font-size: 17.5px; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--fg);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  font-size: 16px;
  line-height: 1.75;
  -webkit-font-smoothing: antialiased;
}
a { color: var(--brand); text-decoration: none; }
a:hover { text-decoration: underline; }
img { max-width: 100%; height: auto; }
.container { width: 100%; max-width: var(--maxw); margin: 0 auto; padding: 0 20px; }

/* header */
.site-header { border-bottom: 1px solid var(--line); position: sticky; top: 0; background: rgba(255,255,255,.92); backdrop-filter: blur(8px); z-index: 10; }
.header-inner { display: flex; align-items: center; justify-content: space-between; gap: 16px; min-height: 60px; }
.brand { font-weight: 700; font-size: 17px; color: var(--fg); letter-spacing: .2px; }
.nav { display: flex; gap: 18px; flex-wrap: wrap; font-size: 14px; }
.nav a { color: var(--muted); }
.nav a:hover { color: var(--brand); text-decoration: none; }

main.container { padding-top: 36px; padding-bottom: 56px; }

/* article */
.post-head h1 { font-size: 30px; line-height: 1.35; margin: 0 0 12px; letter-spacing: -.3px; }
.post-meta { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; color: var(--muted); font-size: 14px; margin-bottom: 24px; }
.post-cover { width: 100%; border-radius: var(--radius); margin-bottom: 24px; display: block; }
.post-body { font-size: 16.5px; }
.post-body h2 { font-size: 22px; margin: 36px 0 12px; }
.post-body h3 { font-size: 18px; margin: 28px 0 10px; }
.post-body p { margin: 0 0 18px; }
.post-body img { border-radius: 8px; margin: 8px 0; }
.post-body pre { background: #f6f8fa; padding: 16px; border-radius: 10px; overflow-x: auto; font-size: 13.5px; line-height: 1.6; }
.post-body code { background: #f6f8fa; padding: 2px 6px; border-radius: 4px; font-size: .9em; }
.post-body pre code { background: none; padding: 0; }
.post-body blockquote { margin: 20px 0; padding: 4px 0 4px 16px; border-left: 3px solid var(--brand); color: var(--muted); }
.post-body table { width: 100%; border-collapse: collapse; margin: 20px 0; font-size: 14.5px; display: block; overflow-x: auto; }
.post-body th, .post-body td { border: 1px solid var(--line); padding: 8px 12px; text-align: left; }
.post-body th { background: #fafbfc; font-weight: 600; }
.post-body ul, .post-body ol { padding-left: 22px; margin: 0 0 18px; }
.post-body li { margin: 6px 0; }

/* chips & badge */
.chips { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 20px; }
.chip { display: inline-block; padding: 3px 10px; border-radius: 999px; background: var(--brand-soft); color: var(--brand); font-size: 12.5px; line-height: 1.6; text-decoration: none; }
.badge { display: inline-block; padding: 3px 10px; border-radius: 999px; background: #fff7ed; color: #c2410c; font-size: 12.5px; }

/* cards */
.section { margin-top: 8px; }
.section-title { font-size: 22px; margin: 0 0 8px; }
.section-desc { color: var(--muted); margin: 0 0 24px; font-size: 15px; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 18px; }
.card { display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; color: inherit; background: #fff; transition: transform .16s ease, box-shadow .16s ease; }
.card:hover { transform: translateY(-2px); box-shadow: 0 8px 24px rgba(15,23,42,.08); text-decoration: none; }
.card-cover { width: 100%; aspect-ratio: 16 / 9; object-fit: cover; display: block; background: #f3f4f6; }
.card-body { padding: 14px 16px 16px; }
.card-body h3 { font-size: 16px; margin: 0 0 6px; line-height: 1.5; }
.card-desc { font-size: 13.5px; color: var(--muted); margin: 0 0 10px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.card-meta { display: flex; align-items: center; gap: 10px; font-size: 12.5px; color: var(--muted); }

/* pagination */
.pagination { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 32px; }
.page-btn { display: inline-flex; align-items: center; justify-content: center; min-width: 36px; height: 36px; padding: 0 12px; border: 1px solid var(--line); border-radius: 8px; font-size: 14px; color: var(--fg); }
.page-btn:hover { border-color: var(--brand); color: var(--brand); text-decoration: none; }
.page-btn.current { background: var(--brand); border-color: var(--brand); color: #fff; }
.page-info { margin-left: auto; font-size: 13px; color: var(--muted); }

/* buttons */
.btn { display: inline-block; padding: 10px 20px; border-radius: 8px; font-size: 15px; }
.btn-primary { background: var(--brand); color: #fff; }
.btn-primary:hover { background: #1d4ed8; text-decoration: none; }
.btn-ghost { border: 1px solid var(--line); color: var(--fg); }

/* footer */
.site-footer { border-top: 1px solid var(--line); padding: 28px 0 36px; margin-top: 40px; }
.footer-inner p { margin: 6px 0; font-size: 13.5px; }
.muted { color: var(--muted); }
.small { font-size: 12.5px; }
.empty { color: var(--muted); padding: 40px 0; text-align: center; }

/* 404 */
.notfound { text-align: center; padding: 80px 0; }
.notfound h1 { font-size: 72px; margin: 0 0 8px; color: var(--muted); letter-spacing: 2px; }

@media (max-width: 640px) {
  body { font-size: 15.5px; }
  .container { padding: 0 16px; }
  .post-head h1 { font-size: 24px; }
  .post-body { font-size: 16px; }
  .cards { grid-template-columns: 1fr; }
  .header-inner { min-height: 54px; }
  .nav { gap: 12px; font-size: 13px; }
  .page-info { width: 100%; margin-left: 0; }
}
"""

EXTRA_CSS = """
/* P1: mobile menu + dark mode + toc */
.nav-toggle{display:none}
.nav-burger{display:none}
.toc{background:var(--surface,#f8fafc);border:1px solid var(--line,#e5e7eb);border-radius:10px;padding:14px 18px;margin:0 0 20px}
.toc ul{list-style:none;margin:8px 0 0;padding:0}
.toc li{margin:4px 0}
.toc-l3{padding-left:16px;font-size:14px}
@media (max-width:720px){
  .header-inner{flex-wrap:wrap}
  .nav-burger{display:block;margin-left:auto;cursor:pointer;font-size:22px;line-height:1}
  .nav{display:none;width:100%;flex-direction:column;align-items:flex-start;gap:10px;padding:10px 0}
  .nav-toggle:checked ~ .nav{display:flex}
}
@media (prefers-color-scheme:dark){
  html{color-scheme:dark}
  body{background:#0f1115;color:#e5e7eb}
  .site-header,.site-footer{background:#151922;border-color:#262b36}
  .card,.side-block{background:#171a21;border-color:#262b36}
  .muted,.section-desc,.card-desc{color:#9ca3af}
  a{color:#93c5fd}
  .post-body{color:#e5e7eb}
  .toc{background:#171a21;border-color:#262b36}
}
"""


FILES: dict[str, str] = {
    "layout.html": LAYOUT,
    "list.html": LIST,
    "detail.html": DETAIL,
    "page.html": PAGE,
    "404.html": NOT_FOUND,
    "partials/meta.html": META_PARTIAL,
    "partials/header.html": HEADER_PARTIAL,
    "partials/footer.html": FOOTER_PARTIAL,
    "partials/card.html": CARD_PARTIAL,
    "partials/blocks.html": BLOCKS_PARTIAL,
    "partials/pagination.html": PAGINATION_PARTIAL,
    "partials/comments.html": COMMENTS_PARTIAL,
    "macros/ui.html": UI_MACROS,
    "assets/style.css": STYLE_CSS + EXTRA_CSS,
    "theme.json": MANIFEST_JSON,
}
