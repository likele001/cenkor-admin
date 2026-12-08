"""官方主题 · Newsroom —— 新闻资讯站（首页轮播 + 主体分栏 + 右侧推荐栏）。

信息架构：

* 首页：全站栏目导航 → 焦点轮播（纯 CSS，可点圆点切换）→ 左新闻流 / 右推荐栏
* 列表页：顶部保留完整栏目导航，左侧新闻列表，右侧同款推荐栏
* 详情页：来源 / 作者 / 时间 / 阅读量 / 置顶推荐标识 / 完整标签 / 正文 /
  相关推荐 / 评论区，右侧推荐栏常驻
* 响应式：≤980px 右侧栏隐藏，正文单列铺满，栏目导航横向滚动

不引入外部字体与 JS，避免阻塞渲染；只依赖主题基线的 layout / meta / 评论组件。
"""

from __future__ import annotations

__all__ = ["FILES", "MANIFEST_JSON"]

MANIFEST_JSON = """{
  "schema_version": 1,
  "key": "newsroom",
  "name": "Newsroom · 新闻资讯",
  "version": "1.0.0",
  "description": "新闻资讯站主题：焦点轮播、左右分栏、右侧推荐栏、完整栏目导航、详情页标签与相关推荐。",
  "author": { "name": "Cenkor", "url": "https://cenkor.com" },
  "license": "MIT",
  "icon": "\U0001F5DE",
  "tags": ["news", "magazine", "editorial", "portal"],
  "requires": {
    "core_version": ">=0.5.16",
    "asset_kinds": ["css"]
  },
  "settings": [
    { "key": "brand_color", "type": "color", "label": "品牌主色", "default": "#b42318", "group": "配色" },
    { "key": "ink_color", "type": "color", "label": "正文墨色", "default": "#17130f", "group": "配色" },
    { "key": "show_hero", "type": "bool", "label": "首页显示焦点轮播", "default": true, "group": "首页" },
    { "key": "hero_title", "type": "text", "label": "轮播空态标题", "default": "今日要闻", "group": "首页" },
    { "key": "hero_subtitle", "type": "textarea", "label": "轮播空态副标题", "default": "关注行业变化，读懂趋势背后的逻辑。", "group": "首页" },
    { "key": "show_rail", "type": "bool", "label": "显示右侧推荐栏", "default": true, "group": "布局" },
    { "key": "default_source", "type": "text", "label": "默认来源", "default": "本站编辑部", "group": "文章" },
    { "key": "default_author", "type": "text", "label": "默认作者", "default": "编辑组", "group": "文章" }
  ],
  "changelog": "1.0.0 新闻资讯主题首版",
  "files": [
    "layout.html", "list.html", "detail.html", "page.html", "404.html",
    "partials/header.html", "partials/footer.html", "partials/card.html",
    "partials/rail.html", "assets/style.css"
  ]
}
"""

LAYOUT = """<!DOCTYPE html>
<html lang="{{ (site.locale or 'zh-CN') }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{% block title %}{{ page.full_title }}{% endblock %}</title>
<meta name="description" content="{{ page.description }}">
<link rel="canonical" href="{{ page.canonical }}">
<link rel="alternate" type="application/rss+xml" title="{{ page.og.site_name }}" href="{{ base_url }}/rss.xml">
{% include "partials/meta.html" %}
{% block head %}{% endblock %}
<style>{{ theme_css|safe }}</style>
<style>:root{--brand:{{ theme.brand_color or '#b42318' }};--ink:{{ theme.ink_color or '#17130f' }}}</style>
{% if is_home and page.home_blocks_css %}<style>{{ page.home_blocks_css|safe }}</style>{% endif %}
<script src="/api/v1/public/track.js" data-site="{{ site.id }}" defer></script>
</head>
<body>
{% include "partials/header.html" %}
{% block hero %}{% endblock %}
<main class="page-wrap">
{% block content %}{% endblock %}
</main>
{% include "partials/footer.html" %}
</body>
</html>
"""

HEADER = """<div class="topbar">
  <div class="topbar-inner">
    <span class="topbar-date">新闻资讯 · 每日更新</span>
    <span class="topbar-tag">权威 · 深度 · 可读</span>
  </div>
</div>
<header class="site-header">
  <div class="header-inner">
    <a class="brand" href="{{ url('home') }}">
      <span class="brand-mark">N</span>
      <span class="brand-name">{{ (site['brand.name'] or site.name or 'Newsroom') }}</span>
    </a>
    <input type="checkbox" id="nav-toggle" class="nav-toggle">
    <label for="nav-toggle" class="nav-burger" aria-label="菜单">☰</label>
    <nav class="site-nav" aria-label="栏目导航">
      <a class="nav-home" href="{{ url('home') }}">首页</a>
      {% for c in categories('news') %}
      <a href="{{ c.url }}">{{ c.name }}{% if c.count %}<em>{{ c.count }}</em>{% endif %}</a>
      {% endfor %}
      {% for item in nav('main') %}
      <a href="{{ item.url }}" target="{{ item.target }}">{{ item.label }}</a>
      {% endfor %}
    </nav>
    <form class="header-search" action="{{ url('search') }}" method="get" role="search">
      <input type="search" name="kw" placeholder="搜索文章…" aria-label="搜索">
      <button type="submit">搜索</button>
    </form>
  </div>
</header>
"""

FOOTER = """<footer class="site-footer">
  <div class="footer-inner">
    <div class="footer-brand-col">
      <p class="footer-brand">{{ (site['brand.name'] or site.name or 'Newsroom') }}</p>
      <p class="footer-desc">{{ (site['brand.description'] or '记录变化，提供判断。') }}</p>
    </div>
    <div class="footer-col">
      <h4>栏目</h4>
      <ul>
        {% for c in categories('news')[:8] %}<li><a href="{{ c.url }}">{{ c.name }}</a></li>{% endfor %}
      </ul>
    </div>
    <div class="footer-col">
      <h4>站点</h4>
      <ul>
        {% for item in nav('footer') %}<li><a href="{{ item.url }}">{{ item.label }}</a></li>{% endfor %}
        <li><a href="{{ base_url }}/sitemap.xml">站点地图</a></li>
        <li><a href="{{ base_url }}/rss.xml">RSS 订阅</a></li>
      </ul>
    </div>
  </div>
  <div class="footer-bottom">
    <span>{% if theme.icp_no is defined and theme.icp_no %}{{ theme.icp_no }} · {% endif %}{{ (site['brand.name'] or site.name) }}</span>
    <span><a href="{{ base_url }}/llms.txt">llms.txt</a></span>
  </div>
</footer>
"""

CARD = """<a class="news-row" href="{{ r.url }}">
  {% if r.cover %}
  <img class="news-thumb" src="{{ r.cover|asset_url }}" alt="{{ r.title }}" loading="lazy" width="168" height="112">
  {% else %}
  <span class="news-thumb news-thumb-empty" aria-hidden="true">N</span>
  {% endif %}
  <div class="news-row-body">
    <div class="news-row-meta">
      {% if r.is_top %}<span class="flag flag-top">置顶</span>{% endif %}
      {% if r.is_recommended %}<span class="flag flag-rec">推荐</span>{% endif %}
      {% if r.category %}<span class="kicker">{{ r.category.name }}</span>{% endif %}
      {% if r.published_at %}<time datetime="{{ r.published_at }}">{{ r.published_at|date }}</time>{% endif %}
    </div>
    <h3>{{ r.title }}</h3>
    {% if r.excerpt %}<p class="news-row-desc">{{ r.excerpt }}</p>{% endif %}
    <div class="news-row-foot">
      <span>{{ r.view_count or 0 }} 阅读</span>
      {% if r.tags %}<span class="dot">·</span><span>{{ r.tags[:3]|join(' / ') }}</span>{% endif %}
    </div>
  </div>
</a>
"""

RAIL = """{% set show_rail = theme.show_rail if theme.show_rail is defined else true %}
{% if show_rail %}
<aside class="col-rail">
  {% set stype = page.content_type_key if page.content_type_key is defined and page.content_type_key else 'news' %}
  {% set pool = content_list(stype, limit=30) %}
  {% set recos = pool|selectattr('is_recommended')|list %}
  <section class="rail-card">
    <h3 class="rail-title">编辑推荐</h3>
    <ol class="rail-rank">
      {% for r in (recos[:5] if recos else pool[:5]) %}
      <li>
        <a href="{{ r.url }}">
          <span class="rail-idx">{{ '%02d'|format(loop.index) }}</span>
          <span class="rail-text">{{ r.title }}</span>
        </a>
      </li>
      {% else %}
      <li class="rail-empty">暂无推荐内容</li>
      {% endfor %}
    </ol>
  </section>
  <section class="rail-card">
    <h3 class="rail-title">热门阅读</h3>
    <ol class="rail-rank">
      {% for r in content_list(stype, limit=5, sort='-view_count') %}
      <li>
        <a href="{{ r.url }}">
          <span class="rail-idx">{{ '%02d'|format(loop.index) }}</span>
          <span class="rail-text">{{ r.title }}</span>
          <span class="rail-hot">{{ r.view_count or 0 }}</span>
        </a>
      </li>
      {% else %}
      <li class="rail-empty">暂无内容</li>
      {% endfor %}
    </ol>
  </section>
  <section class="rail-card">
    <h3 class="rail-title">热门标签</h3>
    <div class="rail-tags">
      {% for t in tags(stype, limit=18) %}
      <a href="{{ url('search') }}?kw={{ t.name|urlencode }}">{{ t.name }}</a>
      {% else %}
      <span class="rail-empty">暂无标签</span>
      {% endfor %}
    </div>
  </section>
  <section class="rail-card rail-note">
    <h3 class="rail-title">关于本站</h3>
    <p>{{ (site['brand.description'] or '持续关注行业变化，提供可读、可用的内容。') }}</p>
  </section>
</aside>
{% endif %}
"""

LIST = """{% extends "layout.html" %}
{% set show_hero = theme.show_hero if theme.show_hero is defined else true %}
{% block hero %}
{% if is_home and show_hero %}
{% set slides = items[:4] %}
<section class="hero" aria-label="焦点内容">
  {% if slides %}
  {% for r in slides %}
  <input class="hero-radio" type="radio" name="hero" id="hero-{{ loop.index }}" {% if loop.first %}checked{% endif %}>
  {% endfor %}
  <div class="hero-slides">
    {% for r in slides %}
    <a class="hero-slide" href="{{ r.url }}"{% if r.cover %} style="background-image:url('{{ r.cover|asset_url }}')"{% endif %}>
      <div class="hero-copy">
        <span class="hero-kicker">{% if r.category %}{{ r.category.name }}{% else %}焦点{% endif %}</span>
        <h2>{{ r.title }}</h2>
        {% if r.excerpt %}<p>{{ r.excerpt }}</p>{% endif %}
      </div>
    </a>
    {% endfor %}
  </div>
  <div class="hero-dots">
    {% for r in slides %}<label for="hero-{{ loop.index }}" aria-label="第 {{ loop.index }} 张"></label>{% endfor %}
  </div>
  {% else %}
  <div class="hero-empty">
    <h2>{{ theme.hero_title if theme.hero_title is defined else '今日要闻' }}</h2>
    <p>{{ theme.hero_subtitle if theme.hero_subtitle is defined else '关注行业变化，读懂趋势背后的逻辑。' }}</p>
  </div>
  {% endif %}
</section>
{% endif %}
{% endblock %}
{% block content %}
<div class="page-grid">
  <div class="col-main">
    <nav class="cat-strip" aria-label="全部栏目">
      <a class="{% if is_home %}active{% endif %}" href="{{ url('home') }}">全部</a>
      {% for c in categories('news') %}
      <a href="{{ c.url }}"{% if page.category_slug is defined and page.category_slug == c.slug %} class="active"{% endif %}>{{ c.name }}<em>{{ c.count }}</em></a>
      {% endfor %}
    </nav>

    {% include "partials/blocks.html" %}

    {% if page.title and not is_home %}<h1 class="page-title">{{ page.title }}</h1>{% endif %}
    {% if page.description and not is_home %}<p class="page-desc">{{ page.description }}</p>{% endif %}

    {% if is_home %}<div class="section-head"><h2>最新资讯</h2><span>按发布时间排序</span></div>{% endif %}

    {% if items %}
      {% if is_home and items[0].cover %}
      <a class="lead" href="{{ items[0].url }}">
        <img class="lead-cover" src="{{ items[0].cover|asset_url }}" alt="{{ items[0].title }}" loading="lazy">
        <div class="lead-copy">
          <div class="news-row-meta">
            {% if items[0].is_top %}<span class="flag flag-top">置顶</span>{% endif %}
            {% if items[0].is_recommended %}<span class="flag flag-rec">推荐</span>{% endif %}
            {% if items[0].category %}<span class="kicker">{{ items[0].category.name }}</span>{% endif %}
            {% if items[0].published_at %}<time datetime="{{ items[0].published_at }}">{{ items[0].published_at|date }}</time>{% endif %}
          </div>
          <h2>{{ items[0].title }}</h2>
          {% if items[0].excerpt %}<p>{{ items[0].excerpt }}</p>{% endif %}
        </div>
      </a>
      {% endif %}
      <div class="news-list">
        {% for r in (items[1:] if is_home and items[0].cover else items) %}
          {% include "partials/card.html" %}
        {% endfor %}
      </div>
    {% else %}
      <p class="empty">该栏目暂无内容。</p>
    {% endif %}
    {% include "partials/pagination.html" %}
  </div>
  {% include "partials/rail.html" %}
</div>
{% endblock %}
"""

DETAIL = """{% extends "layout.html" %}
{% block content %}
<div class="page-grid">
  <div class="col-main">
    <nav class="crumbs" aria-label="面包屑">
      <a href="{{ url('home') }}">首页</a>
      {% if item.category %}<span>/</span><a href="{{ item.category.url }}">{{ item.category.name }}</a>{% endif %}
      <span>/</span><span class="crumbs-now">{{ item.title }}</span>
    </nav>

    <article class="post">
      <header class="post-head">
        <h1>{{ item.title }}</h1>
        <div class="post-meta">
          {% if item.is_top %}<span class="flag flag-top">置顶</span>{% endif %}
          {% if item.is_recommended %}<span class="flag flag-rec">推荐</span>{% endif %}
          {% if item.category %}<a class="kicker" href="{{ item.category.url }}">{{ item.category.name }}</a>{% endif %}
          <span>来源：{{ (item.custom_fields.source if item.custom_fields is defined and item.custom_fields.source else (theme.default_source if theme.default_source is defined else '本站编辑部')) }}</span>
          <span>作者：{{ (item.custom_fields.author if item.custom_fields is defined and item.custom_fields.author else (theme.default_author if theme.default_author is defined else '编辑组')) }}</span>
          {% if item.published_at %}<time datetime="{{ item.published_at }}">{{ item.published_at|date }}</time>{% endif %}
          <span>{{ item.view_count or 0 }} 阅读</span>
          {% if item.ai_generated %}<span class="badge">AI 辅助 · 人工审核</span>{% endif %}
        </div>
        {% if item.tags %}
        <div class="post-tags" aria-label="文章标签">
          {% for t in item.tags %}<a href="{{ url('search') }}?kw={{ t|urlencode }}"># {{ t }}</a>{% endfor %}
        </div>
        {% endif %}
      </header>

      {% if item.cover %}<figure class="post-cover"><img src="{{ item.cover|asset_url }}" alt="{{ item.title }}"><figcaption>{{ item.title }}</figcaption></figure>{% endif %}

      <div class="post-body">{{ item.body_html|safe }}</div>

      {% if item.tags %}
      <div class="post-tags post-tags-foot">
        <span class="tags-label">标签</span>
        {% for t in item.tags %}<a href="{{ url('search') }}?kw={{ t|urlencode }}">{{ t }}</a>{% endfor %}
      </div>
      {% endif %}
    </article>

    {% set rel_hit = related(item, 4) %}
    {% set rel = rel_hit if rel_hit else content_list((item.type if item.type is defined else 'news'), limit=4, exclude=item.id) %}
    {% if rel %}
    <section class="related">
      <div class="section-head"><h2>相关阅读</h2><span>继续了解</span></div>
      <div class="related-grid">
        {% for r in rel %}
        <a class="related-card" href="{{ r.url }}">
          {% if r.cover %}<img src="{{ r.cover|asset_url }}" alt="{{ r.title }}" loading="lazy">{% endif %}
          <h3>{{ r.title }}</h3>
          {% if r.published_at %}<time>{{ r.published_at|date }}</time>{% endif %}
        </a>
        {% endfor %}
      </div>
    </section>
    {% endif %}

    {% if feature('comments') %}
    <section class="comments-wrap" id="comments">
      <div class="section-head"><h2>评论</h2><span>理性讨论，友善表达</span></div>
      {% include "partials/comments.html" %}
    </section>
    {% endif %}
  </div>
  {% include "partials/rail.html" %}
</div>
{% endblock %}
"""

PAGE = """{% extends "layout.html" %}
{% block content %}
<div class="page-grid">
  <div class="col-main">
    <article class="post">
      <header class="post-head"><h1>{{ item.title }}</h1></header>
      {% if item.cover %}<img class="post-cover-img" src="{{ item.cover|asset_url }}" alt="{{ item.title }}">{% endif %}
      <div class="post-body">{{ item.body_html|safe }}</div>
    </article>
  </div>
  {% include "partials/rail.html" %}
</div>
{% endblock %}
"""

NOT_FOUND = """<!DOCTYPE html>
<html lang="{{ (site.locale or 'zh-CN') }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{{ page.full_title }}</title>
<meta name="robots" content="noindex">
<style>{{ theme_css|safe }}</style>
<style>:root{--brand:{{ theme.brand_color or '#b42318' }};--ink:{{ theme.ink_color or '#17130f' }}}</style>
<script src="/api/v1/public/track.js" data-site="{{ site.id }}" defer></script>
</head>
<body>
{% include "partials/header.html" %}
<main class="page-wrap">
  <div class="notfound">
    <p class="notfound-code">404</p>
    <h1>页面不存在或已下线</h1>
    <p>你可以回到首页，或从栏目导航继续浏览。</p>
    <p><a class="btn-primary" href="{{ url('home') }}">返回首页</a></p>
  </div>
</main>
{% include "partials/footer.html" %}
</body>
</html>"""

STYLE = """*,*::before,*::after{box-sizing:border-box}
:root{
  --brand:#b42318;
  --ink:#17130f;
  --paper:#faf7f1;
  --card:#ffffff;
  --line:#e7e0d5;
  --muted:#7a7268;
  --maxw:1200px;
  --serif:"Noto Serif SC","Songti SC","STSong",Georgia,serif;
  --sans:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:16px;line-height:1.75}
a{color:inherit;text-decoration:none}
img{max-width:100%;display:block}
.topbar{background:var(--ink);color:#cfc7ba;font-size:12px;letter-spacing:.06em}
.topbar-inner{max-width:var(--maxw);margin:0 auto;padding:7px 24px;display:flex;justify-content:space-between;gap:12px}
.topbar-tag{color:#a99f92}
.site-header{background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:30}
.header-inner{max-width:var(--maxw);margin:0 auto;padding:0 24px;height:72px;display:flex;align-items:center;gap:26px}
.brand{display:flex;align-items:center;gap:10px;flex-shrink:0}
.brand-mark{width:34px;height:34px;background:var(--brand);color:#fff;display:grid;place-items:center;font-family:var(--serif);font-weight:700;font-size:19px;border-radius:2px}
.brand-name{font-family:var(--serif);font-size:21px;font-weight:700;letter-spacing:.04em}
.site-nav{display:flex;align-items:center;gap:20px;font-size:14.5px;flex:1;min-width:0;overflow:hidden}
.site-nav a{white-space:nowrap;color:#4a443c;padding:6px 0;border-bottom:2px solid transparent}
.site-nav a:hover{color:var(--brand);border-color:var(--brand)}
.site-nav em{font-style:normal;font-size:11px;color:var(--muted);margin-left:3px}
.header-search{display:flex;border:1px solid var(--line);border-radius:2px;overflow:hidden;flex-shrink:0}
.header-search input{border:0;padding:7px 10px;width:150px;outline:none;background:#fff;font-size:13px}
.header-search button{border:0;background:var(--ink);color:#fff;padding:0 14px;cursor:pointer;font-size:13px}
.nav-toggle,.nav-burger{display:none}
.page-wrap{max-width:var(--maxw);margin:0 auto;padding:30px 24px 64px}
.page-grid{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:36px;align-items:start}
.hero{position:relative;max-width:var(--maxw);margin:26px auto 0;padding:0 24px}
.hero-radio{position:absolute;opacity:0;pointer-events:none}
.hero-slides{position:relative;aspect-ratio:21/9;border-radius:3px;overflow:hidden;background:var(--ink)}
.hero-slide{position:absolute;inset:0;background-size:cover;background-position:center;opacity:0;visibility:hidden;transition:opacity .5s ease;display:flex;align-items:flex-end}
.hero-slide::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(10,8,6,.05) 20%,rgba(10,8,6,.82) 100%)}
.hero-copy{position:relative;z-index:2;padding:34px 40px;color:#fff;max-width:760px}
.hero-kicker{display:inline-block;background:var(--brand);padding:3px 10px;font-size:12px;letter-spacing:.12em;margin-bottom:12px}
.hero-copy h2{margin:0 0 10px;font-family:var(--serif);font-size:34px;line-height:1.35;letter-spacing:.01em}
.hero-copy p{margin:0;color:#ded7cc;font-size:15px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.hero-dots{position:absolute;right:46px;bottom:26px;z-index:3;display:flex;gap:8px}
.hero-dots label{width:9px;height:9px;border-radius:50%;background:rgba(255,255,255,.42);cursor:pointer}
#hero-1:checked~.hero-slides .hero-slide:nth-child(1),
#hero-2:checked~.hero-slides .hero-slide:nth-child(2),
#hero-3:checked~.hero-slides .hero-slide:nth-child(3),
#hero-4:checked~.hero-slides .hero-slide:nth-child(4){opacity:1;visibility:visible}
#hero-1:checked~.hero-dots label:nth-child(1),
#hero-2:checked~.hero-dots label:nth-child(2),
#hero-3:checked~.hero-dots label:nth-child(3),
#hero-4:checked~.hero-dots label:nth-child(4){background:#fff}
.hero-empty{aspect-ratio:21/7;background:linear-gradient(120deg,#1c1712,#3a2a20);color:#fff;display:flex;flex-direction:column;justify-content:center;padding:0 46px}
.hero-empty h2{font-family:var(--serif);font-size:36px;margin:0 0 8px}
.cat-strip{display:flex;gap:6px;overflow-x:auto;padding:6px 0 14px;border-bottom:1px solid var(--line);scrollbar-width:none}
.cat-strip::-webkit-scrollbar{display:none}
.cat-strip a{flex-shrink:0;padding:6px 14px;border:1px solid var(--line);border-radius:999px;font-size:13.5px;color:#4a443c;background:#fff}
.cat-strip a:hover{border-color:var(--brand);color:var(--brand)}
.cat-strip a.active{background:var(--brand);border-color:var(--brand);color:#fff}
.cat-strip em{font-style:normal;font-size:11px;opacity:.7;margin-left:4px}
.section-head{display:flex;align-items:baseline;justify-content:space-between;margin:26px 0 14px;border-bottom:2px solid var(--ink);padding-bottom:8px}
.section-head h2{margin:0;font-family:var(--serif);font-size:22px;letter-spacing:.03em}
.section-head span{font-size:12px;color:var(--muted);letter-spacing:.08em}
.lead{display:grid;grid-template-columns:1.15fr 1fr;gap:22px;background:var(--card);border:1px solid var(--line);padding:16px;margin-bottom:8px}
.lead-cover{width:100%;height:100%;min-height:210px;object-fit:cover}
.lead-copy{display:flex;flex-direction:column;justify-content:center}
.lead-copy h2{margin:8px 0;font-family:var(--serif);font-size:27px;line-height:1.4}
.lead-copy p{margin:0;color:#5d564d;font-size:14.5px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.news-row{display:grid;grid-template-columns:168px minmax(0,1fr);gap:18px;padding:20px 0;border-bottom:1px solid var(--line)}
.news-thumb{width:168px;height:112px;object-fit:cover;background:#e9e2d7}
.news-thumb-empty{display:grid;place-items:center;font-family:var(--serif);font-size:32px;color:#b9ae9f}
.news-row-body{min-width:0}
.news-row-meta{display:flex;align-items:center;gap:10px;font-size:12px;color:var(--muted);flex-wrap:wrap}
.kicker{color:var(--brand);font-weight:600}
.news-row h3{margin:6px 0 6px;font-family:var(--serif);font-size:20px;line-height:1.45;transition:color .15s}
.news-row:hover h3{color:var(--brand)}
.news-row-desc{margin:0;color:#5d564d;font-size:14px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.news-row-foot{margin-top:8px;font-size:12px;color:var(--muted);display:flex;gap:6px;flex-wrap:wrap}
.flag{display:inline-block;padding:1px 7px;font-size:11.5px;color:#fff;border-radius:2px}
.flag-top{background:#b42318}
.flag-rec{background:#1f7a5a}
.dot{color:#c3b9aa}
.page-title{font-family:var(--serif);font-size:30px;margin:24px 0 6px}
.page-desc{color:var(--muted);margin:0 0 10px;font-size:14px}
.empty{color:var(--muted);padding:40px 0;text-align:center}
.col-rail{position:sticky;top:96px;display:flex;flex-direction:column;gap:20px}
.rail-card{background:var(--card);border:1px solid var(--line);padding:18px 18px 14px}
.rail-title{margin:0 0 12px;font-family:var(--serif);font-size:17px;border-left:3px solid var(--brand);padding-left:9px;line-height:1.2}
.rail-rank{list-style:none;margin:0;padding:0}
.rail-rank li{padding:9px 0;border-bottom:1px dashed #ece5da}
.rail-rank li:last-child{border:0}
.rail-rank a{display:flex;gap:9px;align-items:flex-start;font-size:14px;line-height:1.5}
.rail-idx{font-family:var(--serif);color:var(--brand);font-size:13px;flex-shrink:0;padding-top:1px}
.rail-text{flex:1;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.rail-rank a:hover .rail-text{color:var(--brand)}
.rail-hot{font-size:11px;color:var(--muted);flex-shrink:0}
.rail-tags{display:flex;flex-wrap:wrap;gap:7px}
.rail-tags a{font-size:12.5px;padding:3px 9px;background:#f3eee6;color:#5d564d;border-radius:2px}
.rail-tags a:hover{background:var(--brand);color:#fff}
.rail-note p{margin:0;font-size:13px;color:var(--muted);line-height:1.7}
.rail-empty{font-size:13px;color:var(--muted)}
.crumbs{font-size:12.5px;color:var(--muted);display:flex;gap:7px;flex-wrap:wrap;margin-bottom:18px}
.crumbs a:hover{color:var(--brand)}
.crumbs-now{color:#4a443c;max-width:52ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.post-head h1{font-family:var(--serif);font-size:36px;line-height:1.35;margin:0 0 14px;letter-spacing:.01em}
.post-meta{display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:13px;color:var(--muted);padding-bottom:14px;border-bottom:1px solid var(--line)}
.badge{background:#eef6f2;color:#1f7a5a;padding:2px 8px;font-size:11.5px;border-radius:2px}
.post-tags{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 0}
.post-tags a{font-size:12.5px;color:var(--brand);background:#fdf2f0;padding:3px 9px;border-radius:2px}
.post-tags a:hover{background:var(--brand);color:#fff}
.post-tags-foot{margin:30px 0 0;padding-top:16px;border-top:1px solid var(--line);align-items:center}
.tags-label{font-size:12px;color:var(--muted);letter-spacing:.1em;margin-right:4px}
.post-cover{margin:24px 0 8px}
.post-cover img{width:100%}
.post-cover figcaption{font-size:12px;color:var(--muted);padding-top:7px;text-align:center}
.post-cover-img{width:100%;margin:20px 0}
.post-body{font-size:16.5px;line-height:1.95;color:#2b2620;margin-top:22px}
.post-body h2{font-family:var(--serif);font-size:24px;margin:34px 0 12px;padding-left:12px;border-left:4px solid var(--brand)}
.post-body h3{font-family:var(--serif);font-size:19px;margin:26px 0 10px}
.post-body p{margin:14px 0}
.post-body a{color:var(--brand);border-bottom:1px solid rgba(180,35,24,.35)}
.post-body a:hover{border-bottom-color:var(--brand)}
.post-body img{margin:20px auto;border-radius:2px}
.post-body blockquote{margin:22px 0;padding:14px 18px;background:#f5efe6;border-left:4px solid #d8c9b6;color:#4a443c}
.post-body ul,.post-body ol{padding-left:22px}
.post-body li{margin:6px 0}
.post-body table{width:100%;border-collapse:collapse;margin:20px 0;font-size:14px}
.post-body th,.post-body td{border:1px solid var(--line);padding:8px 10px;text-align:left}
.post-body th{background:#f5efe6}
.related{margin-top:44px}
.related-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.related-card{background:var(--card);border:1px solid var(--line);padding:12px;display:block}
.related-card img{width:100%;height:132px;object-fit:cover;margin-bottom:9px}
.related-card h3{margin:0 0 6px;font-family:var(--serif);font-size:15.5px;line-height:1.5}
.related-card:hover h3{color:var(--brand)}
.related-card time{font-size:11.5px;color:var(--muted)}
.comments-wrap{margin-top:44px;border-top:1px solid var(--line);padding-top:6px}
.notfound{max-width:560px;margin:80px auto;text-align:center}
.notfound-code{font-family:var(--serif);font-size:84px;color:var(--line);margin:0;line-height:1}
.notfound h1{font-family:var(--serif);font-size:24px;margin:8px 0}
.btn-primary{display:inline-block;background:var(--brand);color:#fff;padding:9px 20px;border-radius:2px}
.site-footer{background:var(--ink);color:#cfc7ba;margin-top:20px}
.footer-inner{max-width:var(--maxw);margin:0 auto;padding:44px 24px 28px;display:grid;grid-template-columns:1.4fr 1fr 1fr;gap:30px}
.footer-brand{font-family:var(--serif);font-size:19px;color:#fff;margin:0 0 8px}
.footer-desc{font-size:13px;color:#a99f92;margin:0}
.footer-col h4{margin:0 0 10px;font-size:13px;color:#fff;letter-spacing:.1em}
.footer-col ul{list-style:none;margin:0;padding:0;font-size:13px}
.footer-col li{margin:7px 0}
.footer-col a:hover{color:#fff}
.footer-bottom{max-width:var(--maxw);margin:0 auto;padding:14px 24px;border-top:1px solid #2a241e;display:flex;justify-content:space-between;font-size:12px;color:#8f867a;flex-wrap:wrap;gap:8px}
@media (max-width:1100px){
  .site-nav{gap:14px;font-size:13.5px}
  .header-search input{width:110px}
  .page-grid{grid-template-columns:minmax(0,1fr) 290px;gap:26px}
}
@media (max-width:980px){
  .col-rail{display:none}
  .page-grid{grid-template-columns:minmax(0,1fr)}
  .header-search{display:none}
  .site-nav{display:none;position:absolute;left:0;right:0;top:72px;background:#fff;border-bottom:1px solid var(--line);padding:12px 20px;flex-direction:column;align-items:flex-start;gap:4px;max-height:60vh;overflow:auto}
  .nav-burger{display:block;margin-left:auto;font-size:22px;cursor:pointer}
  .nav-toggle:checked~.site-nav{display:flex}
  .header-inner{position:relative}
  .hero{padding:0 16px;margin-top:16px}
  .hero-slides{aspect-ratio:4/3}
  .hero-copy{padding:22px}
  .hero-copy h2{font-size:24px}
  .hero-copy p{display:none}
  .hero-dots{right:26px;bottom:18px}
  .lead{grid-template-columns:1fr}
  .lead-cover{min-height:190px}
  .lead-copy h2{font-size:22px}
  .post-head h1{font-size:27px}
  .post-body{font-size:16px}
  .related-grid{grid-template-columns:1fr}
  .footer-inner{grid-template-columns:1fr;gap:22px}
  .page-wrap{padding:20px 16px 48px}
}
@media (max-width:560px){
  .topbar-inner{padding:6px 16px;font-size:11px}
  .header-inner{padding:0 16px;height:62px}
  .brand-name{font-size:18px}
  .site-nav{top:62px}
  .news-row{grid-template-columns:118px minmax(0,1fr);gap:12px;padding:16px 0}
  .news-thumb{width:118px;height:82px}
  .news-row h3{font-size:16.5px}
  .news-row-desc{display:none}
  .hero-slides{aspect-ratio:1/1}
  .hero-empty{aspect-ratio:1/1;padding:0 24px}
  .hero-empty h2{font-size:27px}
  .section-head h2{font-size:19px}
  .post-head h1{font-size:23px}
  .post-body h2{font-size:21px}
}
"""

FILES = {
    "layout.html": LAYOUT,
    "list.html": LIST,
    "detail.html": DETAIL,
    "page.html": PAGE,
    "404.html": NOT_FOUND,
    "partials/header.html": HEADER,
    "partials/footer.html": FOOTER,
    "partials/card.html": CARD,
    "partials/rail.html": RAIL,
    "assets/style.css": STYLE,
}
