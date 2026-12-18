"""MCP AI Guide · 分主题按需加载的接入指南。

设计目的：避免把全量 schema 与接口说明一次性塞进模型上下文。
Agent 先读 ``guide://index`` 拿到目录，再按主题只读单个 guide。

内容模型的真实字段定义不在本文件复制，统一由
``cms_list_content_types`` / ``cms_describe_content_type`` 实时从库内读取，
保证指南与数据模型同源、不漂移。
"""

from __future__ import annotations

from typing import Any

GUIDE_PREFIX = "guide://"

# 主题注册表：key -> 展示信息与静态 Markdown 正文。
GUIDES: dict[str, dict[str, str]] = {
    "index": {
        "name": "接入指南目录",
        "description": "MCP 接入总览与可用指南主题清单，先读这个再按需取单主题。",
        "body": """# Mosaic CMS 接入指南（目录）

本指南按主题拆分，按需读取单个主题，不要一次性加载全部。

- `guide://content-types`  如何探查内容模型与字段
- `guide://entries`        条目生命周期、状态机与发布确认
- `guide://taxonomy`       栏目 / 产品 / 媒体 / 站点配置查询约定
- `guide://seo`            SEO 字段与优化建议入口
- `guide://safety`         只读锁、破坏性操作确认词与错误语义

内容模型的真实字段定义不走本指南，调 `cms_list_content_types` /
`cms_describe_content_type` 实时获取，避免指南与库内字段漂移。
""",
    },
    "content-types": {
        "name": "内容模型探查",
        "description": "如何列出内容模型、读取字段定义，以及创建条目前后的探查顺序。",
        "body": """# 内容模型探查

1. 先调 `cms_list_content_types` 看有哪些模型（key、名称、字段数）。
2. 再调 `cms_describe_content_type(key)` 取该模型完整字段：
   `field_key`、`label`、`field_type`、`required`、`choices`、`validation`。
3. 创建条目必须先用第 2 步确认字段，不要猜测字段名。
4. 内容模型是全局元数据，不按站点隔离。
""",
    },
    "entries": {
        "name": "条目生命周期与状态机",
        "description": "条目状态流转、草稿/发布/删除/恢复的写入口径与确认词要求。",
        "body": """# 条目生命周期与状态机

状态：`draft`（草稿）→ `pending_review`（待审核）→ `approved`（通过）→
`published`（已发布）；另有 `future`（定时未来态）、`expired`（过期）、`rejected`（驳回）。

写入口径：
- `cms_create_entry` 只能建 `draft`，不会对外可见。
- `cms_update_entry` 的 `content` / `custom_fields` / `seo` 与现有值合并，不是整体替换。
- `cms_publish_entry` 转为 `published`，属对外可见动作，必须带 `confirm="同意发布"`。
- `cms_delete_entry` 软删除，可由 `cms_restore_entry` 恢复；两者都需对应 `confirm` 确认词。
- 条目 slug 在同一站点 + 内容模型内唯一；手填 `url_path` 全站唯一。
""",
    },
    "taxonomy": {
        "name": "栏目 / 产品 / 媒体 / 配置查询约定",
        "description": "栏目、产品、媒体库、站点配置等只读工具的入参与返回约定。",
        "body": """# 栏目 / 产品 / 媒体 / 站点配置查询约定

- 栏目：`cms_list_categories`（可按 `content_type_key` 过滤），`cms_get_category` 按 id/slug 取详情。
- 产品：`cms_list_products`（可按 `line` 过滤），`cms_get_product` 按 id/slug 取详情。
- 媒体：`cms_list_media`（可按 `mime_prefix` 过滤，如 `image/`），返回 url/mime/width/height/alt。
- 站点配置：`cms_get_site_config(key)` 读品牌、SEO 默认值、联系方式等 KV。

列表工具支持 `limit`（默认 20，上限 100）。
""",
    },
    "seo": {
        "name": "SEO 字段与优化入口",
        "description": "条目与产品的 SEO 字段存放位置，以及优化建议的获取入口。",
        "body": """# SEO 字段与优化入口

- 条目 SEO 存 `seo` 字段：title / description / keywords / OG 等。
- 产品 SEO 字段：`seo_title` / `seo_description` / `seo_keywords`。
- 内链与 SEO 建议由站内 AI 能力提供；本接口不直接改写线上内容。
- 不要在正文里堆砌关键词，保持自然植入。
""",
    },
    "safety": {
        "name": "安全边界与错误语义",
        "description": "只读锁、破坏性操作确认词、Token 保管与错误码约定。",
        "body": """# 安全边界与错误语义

- `MCP_ALLOW_WRITE=false` 时所有写工具被拒，当前为只读模式。
- 破坏性动作（删除/恢复）与发布必须带 `confirm` 确认词；缺省只回提示，不落库。
- 不要把真实 Token 写进聊天、JSON、Markdown 或 Git；Token 只走环境变量或请求头。
- 错误语义：参数非法 → 校验报错；实体不存在 → 提示不存在；只读锁/越权 → 拒绝；
  下游 AI 或存储不可用 → 内部错误。
- 本接口不开放裸 JS；第三方内容只能走隔离沙箱。
""",
    },
}


def list_guides() -> list[dict[str, Any]]:
    """返回 Guide 主题的 resources 描述（不含正文，避免一次性下发）。"""
    return [
        {
            "uri": f"{GUIDE_PREFIX}{key}",
            "name": info["name"],
            "description": info["description"],
            "mimeType": "text/markdown",
        }
        for key, info in GUIDES.items()
    ]


def read_guide(uri: str) -> dict[str, Any]:
    """按 URI 读取单个 Guide 正文。未命中抛 KeyError 由调用方转成参数错误。"""
    key = uri[len(GUIDE_PREFIX):].strip("/")
    info = GUIDES[key]
    return {"uri": uri, "mimeType": "text/markdown", "text": info["body"]}


__all__ = ["GUIDES", "GUIDE_PREFIX", "list_guides", "read_guide"]
