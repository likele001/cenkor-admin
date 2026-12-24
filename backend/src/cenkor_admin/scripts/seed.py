"""Seed 脚本：初始化默认管理员 + 角色/权限/菜单 + CMS 默认数据"""
from __future__ import annotations

import asyncio
import os
import secrets
import string
from datetime import UTC

import structlog
from sqlalchemy import select

from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import models as cms_models
from cenkor_admin.apps.rbac import models as rbac_models
from cenkor_admin.core.db import AsyncSessionLocal, async_engine
from cenkor_admin.core.security import hash_password

log = structlog.get_logger()


# ---- 种子数据 ----
DEFAULT_PERMISSIONS = [
    # CMS —— 内容引擎（V2）。这些码此前只在前端路由守卫里出现、
    # 从未进库，导致「角色里找不到」，非超管一律进不去。
    ("cms:content_types:read", "API", "查看内容类型"),
    ("cms:content_types:write", "API", "编辑内容类型"),
    ("cms:field_definitions:read", "API", "查看字段定义"),
    ("cms:field_definitions:write", "API", "编辑字段定义"),
    ("cms:categories:read", "API", "查看分类"),
    ("cms:categories:write", "API", "编辑分类"),
    ("cms:tags:read", "API", "查看标签"),
    ("cms:tags:write", "API", "编辑标签"),
    ("cms:entries:read", "API", "查看通用内容"),
    ("cms:entries:write", "API", "编辑通用内容"),
    ("cms:entry:review", "API", "审核通用内容（发布/驳回）"),
    # CMS —— AI 能力。read 只看得见配置概览和用量；manage 能改服务商与密钥。
    ("cms:ai:read", "API", "查看 AI 能力配置"),
    ("cms:ai:manage", "API", "管理 AI 服务商与密钥"),
    # CMS —— 旧三条线（产品/案例/新闻）
    ("cms:product:read", "API", "查看产品"),
    ("cms:product:write", "API", "编辑产品"),
    ("cms:case:read", "API", "查看案例"),
    ("cms:case:write", "API", "编辑案例"),
    ("cms:news:read", "API", "查看新闻"),
    ("cms:news:write", "API", "编辑新闻"),
    ("cms:site:read", "API", "查看站点配置"),
    ("cms:site:write", "API", "编辑站点配置"),
    # RBAC
    ("rbac:user:read", "API", "查看用户"),
    ("rbac:user:write", "API", "编辑用户"),
    ("rbac:role:read", "API", "查看角色"),
    ("rbac:role:write", "API", "编辑角色"),
    ("rbac:permission:read", "API", "查看权限"),
    ("rbac:menu:read", "API", "查看菜单"),
    ("rbac:menu:write", "API", "编辑菜单"),
    # 媒体
    ("media:upload", "API", "上传媒体"),
    # 系统
    ("system:audit:read", "API", "查看审计日志"),
    # 应用商店：审核链专用码。以前复用 rbac:role:write，于是「能改角色」与
    # 「能过审/装应用」是同一道闸 —— 授权一个运营岗去审应用，顺手就把 RBAC 交出去了。
    ("store:review", "API", "审核应用商店提交并安装"),
    # 上架与审核分离：审核只判「内容合规」，上架才决定「对外可见/可下载」。
    # 两个码互不隐含，运营可持 review 无 publish，商务可持 publish 无 review。
    ("app.store.review", "API", "审核应用提交（不负责上架）"),
    ("app.store.publish", "API", "应用上架 / 撤回上架"),
    # 通知
    ("notification:read", "API", "查看通知列表"),
    ("notification:write", "API", "管理通知"),
    # 前台用户管理
    ("portal:users:read", "API", "查看前台用户"),
    ("portal:users:write", "API", "管理前台用户"),
    # 公告管理
    ("announcements:read", "API", "查看公告"),
    ("announcements:write", "API", "管理公告"),
    # 工单系统
    ("tickets:read", "API", "查看工单"),
    ("tickets:write", "API", "管理工单"),
    ("tickets:assign", "API", "分配工单"),
    # 链接收藏
    ("links:read", "API", "查看链接"),
    ("links:write", "API", "管理链接"),
    # 系统设置
    ("settings:read", "API", "查看系统设置"),
    ("settings:write", "API", "编辑系统设置"),
    # 第三方登录：read 看配置与回调地址，write 改凭证/开关/域名
    ("sso:config:read", "API", "查看登录方式配置"),
    ("sso:config:write", "API", "管理登录方式配置"),
]

DEFAULT_MENUS = [
    # (key, parent, title, icon, path, sort)
    ("dashboard", None, "Dashboard", "layout-dashboard", "/", 10),
    ("cms", None, "内容管理", "newspaper", None, 50),
    # AI 两项排组首：建模 → 配置。写作入口放在下方「AI 内容中心」组首。
    ("cms:ai-builder", "cms", "AI 建模向导", "🤖", "/cms/ai-builder", 44),
    ("cms:ai-settings", "cms", "AI 能力配置", "✨", "/cms/ai-settings", 46),
    ("cms:search", "cms", "内容搜索", "🔍", "/cms/search", 47),
    ("cms:content-types", "cms", "内容类型", "layers", "/cms/content-types", 48),
    ("cms:languages", "cms", "语言管理", "languages", "/cms/languages", 49),
    ("cms:categories", "cms", "分类管理", "folder-tree", "/cms/categories", 50),
    ("cms:tags", "cms", "标签管理", "tags", "/cms/tags", 51),
    ("cms:entry-links", "cms", "内链管理", "link", "/cms/entry-links", 51),
    ("cms:entries", "cms", "通用内容", "file-stack", "/cms/entries", 52),
    ("cms:templates", "cms", "模板预览", "layout-template", "/cms/templates", 53),
    ("cms:theme-market", "cms", "模板市场", "store", "/cms/theme-market", 54),
    ("cms:products", "cms", "产品", "package", "/cms/products", 54),
    ("cms:cases", "cms", "案例", "briefcase", "/cms/cases", 55),
    # 新闻入口已隐藏（2026-12-16）：统一走通用内容，旧 cms_news 仅保留历史数据。
    # ("cms:news", "cms", "新闻", "file-text", "/cms/news", 56),
    ("cms:sites", "cms", "站点管理", "globe", "/cms/sites", 57),
    ("cms:site-plans", "cms", "建站方案", "sparkles", "/cms/site-plans", 58),
    ("cms:site", "cms", "站点配置", "settings", "/cms/site", 59),
    ("cms:url-rules", "cms", "URL 规则", "link", "/cms/url-rules", 61),
    # 运维闭环：接口早已就位，2026-11-29 补前端入口，否则功能建好了也摸不到。
    ("cms:monitor", "cms", "站点巡检", "activity", "/cms/monitor", 62),
    ("cms:sensitive-words", "cms", "敏感词库", "shield", "/cms/sensitive-words", 63),
    ("cms:delivery", "cms", "发布分发", "upload-cloud", "/cms/delivery", 64),
    # AI 内容中心：低频但必备的 AI 能力集中在此，避免散落各处点不到。
    # 写作是最高频的 AI 动作，放组首；建模向导与能力配置仍挂在「内容管理」组首。
    ("cms-ai-center", None, "AI 内容中心", "🧠", None, 40),
    ("cms:ai-workbench", "cms-ai-center", "AI 写作", "🪄", "/cms/ai-workbench", 39),
    ("cms:ai-home", "cms-ai-center", "AI 驾驶舱", "✨", "/cms/ai", 40),
    ("cms:ai-batch", "cms-ai-center", "批量生产", "✨", "/cms/ai-batch", 41),
    ("cms:ai-knowledge", "cms-ai-center", "知识库", "✨", "/cms/ai-knowledge", 42),
    ("cms:ai-landing", "cms-ai-center", "落地页工坊", "✨", "/cms/ai-landing", 43),
    ("cms:ai-workflow", "cms-ai-center", "工作流编排", "✨", "/cms/ai-workflow", 44),
    ("cms:ai-prompts", "cms-ai-center", "提示词管理", "✨", "/cms/ai-prompts", 45),
    ("cms:ai-health", "cms-ai-center", "内容体检", "✨", "/cms/ai-health", 46),
    ("cms:ai-quality", "cms-ai-center", "AI 质量台", "✨", "/cms/ai-quality", 47),
    ("cms:ai-ask", "cms-ai-center", "问答自测", "✨", "/cms/ai-ask", 48),
    ("cms:ai-gaps", "cms-ai-center", "选题缺口", "✨", "/cms/ai-gaps", 49),
    ("cms:content-analytics", "cms-ai-center", "内容效果", "✨", "/cms/analytics", 50),
    ("cms:operations", "cms-ai-center", "运营看板", "✨", "/cms/operations", 49),
    ("cms:publish-channels", "cms-ai-center", "分发渠道", "✨", "/cms/publish-channels", 51),
    ("cms:ai-usage", "cms-ai-center", "AI 用量", "✨", "/cms/ai-usage", 52),
    ("cms:ai-memory", "cms-ai-center", "AI 记忆", "✨", "/cms/ai-memory", 53),
    ("cms:media", "cms", "媒体库", "image", "/cms/media", 58),
    ("builder", "cms", "页面构建", "🧩", "/builder/pages", 90),
    ("system", None, "系统", "settings-2", None, 90),
    ("system:users", "system", "用户", "users", "/system/users", 91),
    ("system:portal-users", "system", "前台会员", "users", "/system/portal-users", 94),
    ("system:roles", "system", "角色", "shield", "/system/roles", 92),
    ("system:menus", "system", "菜单", "menu", "/system/menus", 93),
    # 应用中心：列出/安装/启停平台 App（前端 frontend/admin-web 的 AppsView.vue，
    # 接口 /api/v1/system/apps）。此前未纳入种子 → 全新部署侧边栏没有入口，
    # 用户「装了 App 却找不到应用中心」。seed 幂等，老库执行后会自动补挂到超管。
    ("system:apps", "system", "应用中心", "puzzle", "/system/apps", 94),
    ("system:audit", "system", "审计日志", "history", "/system/audit", 99),
    ("system:notifications", "system", "通知管理", "bell", "/system/notifications", 95),
    ("system:settings", "system", "系统设置", "settings-2", "/system/settings", 96),
    # 平台工具：这些页面前端路由一直都在，但菜单定义长期只存在于数据库
    # （早年在「菜单管理」里手工加的行），全新部署侧边栏看不到入口。
    # 2026-11-02 用「前端路由 × 生产库菜单 × 种子清单」三方对账后补齐。
    ("system:webhooks", "system", "事件推送", "⚡", "/system/webhooks", 90),
    ("system:notification-channels", "system", "通知渠道", "bell", "/system/notification-channels", 91),
    ("system:redirects", "system", "URL重定向", "↪️", "/system/redirects", 90),
    ("system:comments", "system", "评论管理", "💬", "/system/comments", 90),
    ("system:forms", "system", "表单问卷", "📋", "/system/forms", 90),
    ("system:codegen", "system", "代码生成", "🪄", "/system/codegen", 97),
    # 第三方登录配置。前台登录页的渠道按钮由 /api/v1/public/sso/login-config
    # 动态下发，后台只负责填凭证与开关，所以入口放在「系统」组而不是内容组。
    ("system:sso", "system", "登录方式", "🔐", "/system/sso", 98),
    ("system:upgrade", "system", "在线升级", "🔧", "/system/upgrade", 99),
]

DEFAULT_ROLES = [
    # (code, name, description, is_system, permissions, menus)
    (
        "super_admin", "超级管理员", "拥有所有权限", True,
        [p[0] for p in DEFAULT_PERMISSIONS],  # all
        [m[0] for m in DEFAULT_MENUS],
    ),
    (
        "cms_editor", "内容编辑", "可管理 CMS 内容", False,
        ["cms:content_types:read", "cms:field_definitions:read",
         "cms:categories:read", "cms:categories:write",
         "cms:tags:read", "cms:tags:write",
         "cms:entries:read", "cms:entries:write",
         "cms:product:read", "cms:product:write", "cms:case:read", "cms:case:write",
         "cms:news:read", "cms:news:write", "cms:site:read", "media:upload",
         # AI 只读：编辑能看到当前绑了哪个模型、额度够不够，但不能碰密钥
         "cms:ai:read"],
        ["dashboard", "cms", "cms:ai-settings", "cms:search", "cms:content-types",
         "cms:languages", "cms:categories", "cms:tags", "cms:entries", "cms:templates",
         "cms:theme-market", "cms:products", "cms:cases",
         "cms:sites", "cms:site-plans", "cms:site", "cms:media"],
    ),
    (
        "viewer", "访客", "只读权限", False,
        ["cms:content_types:read", "cms:field_definitions:read", "cms:categories:read",
         "cms:tags:read", "cms:entries:read",
         "cms:product:read", "cms:case:read", "cms:news:read", "cms:site:read"],
        ["dashboard", "cms", "cms:search", "cms:content-types", "cms:categories",
         "cms:tags", "cms:entries", "cms:products", "cms:cases",
         "cms:sites", "cms:site-plans", "cms:site"],
    ),
]

ADMIN_PASSWORD_ENV = "CENKOR_ADMIN_PASSWORD"

DEFAULT_USERS = [
    # (email, username, password, nickname, is_superuser, roles)
    # ⚠️ password 一律留 None。把默认口令写死在源码里 = 所有实例共用同一把钥匙，
    #    而且会随公开仓库一起发出去（本仓库历史上就这样泄露过 admin123，
    #    还被印到了公网官网的部署页上）。
    #    取值顺序：环境变量 CENKOR_ADMIN_PASSWORD → 随机强口令（首次初始化时打印一次）。
    ("admin@cenkor.cn", "admin", None, "超级管理员", True, ["super_admin"]),
]


def _generate_admin_password(length: int = 16) -> str:
    """生成随机管理员口令（未提供 CENKOR_ADMIN_PASSWORD 时使用）。"""
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    return "".join(secrets.choice(alphabet) for _ in range(length))

DEFAULT_SITE_CONFIGS = [
    ("brand.name", "辰科", "品牌中文名"),
    ("brand.name_en", "Cenkor", "品牌英文名"),
    ("brand.domain", "cenkor.cn", "主域名"),
    ("brand.tagline", "让企业软件 更简单 更智能", "品牌 tagline"),
    ("brand.description", "辰科（Cenkor）专注企业级软件与 AI 智能化解决方案，为不同行业提供可私有化、可扩展的产品矩阵。", "品牌描述"),
    ("contact.email", "contact@cenkor.cn", "联系邮箱"),
    ("contact.bd_email", "bd@cenkor.cn", "商务合作邮箱"),
    ("contact.support_email", "support@cenkor.cn", "技术支持邮箱"),
]

DEFAULT_PRODUCTS = [
    # (slug, name, chinese_name, tagline, line, stack, desc, features, is_flagship, is_open_source, github, demo, license, sort, website)
    (
        "thinkmes", "ThinkMES", None, "多租户 MES 系统", "manufacturing",
        "ThinkPHP 8 / MySQL / Layui",
        "基于 KeleAdmin 底座的多租户 MES 系统，面向中小型加工厂，覆盖从订单接收到成品出库的全流程。支持多租户隔离、套餐计费、域名绑定，可私有化部署。",
        [
            "订单管理：创建/编辑/跟踪订单，支持批量导入",
            "产品与 BOM：产品库 + 物料清单 + 工艺路线配置",
            "生产计划：排产、工序分配、产能负荷分析",
            "质检管理：质检标准、质检记录、不合格品处理",
            "库存管理：入库/出库/盘点、安全库存预警",
            "采购管理：采购单、供应商管理、采购对账",
            "工资核算：计件/计时工资、工资条、统计报表",
            "数据大屏：产量趋势、良率分析、实时看板",
            "溯源码：一物一码，扫码查询全生产链路",
            "小程序：员工扫码报工、查看工资",
            "多租户：数据隔离、套餐管理、域名绑定",
            "应用中心：按需安装扩展模块"
        ],
        False, False, "https://github.com/likele001/thinkmes", None, None, 1, "https://thinkmes.cenkor.cn",
    ),
    (
        "aisaas", "AIsaas", None, "KeleAdmin SaaS 版", "enterprise",
        "ThinkPHP 8 / MySQL / Composer",
        "基于 KeleAdmin 底座的 SaaS 版本，为企业提供完整的多租户 SaaS 交付能力。内置应用市场，支持租户自助安装业务模块，适合需要快速交付多个租户的场景。",
        [
            "KeleAdmin 多租户底座：数据隔离、租户管理",
            "应用市场：业务模块 zip 上传安装/卸载",
            "套餐计费：套餐配置、订单、续费、升级",
            "RBAC 权限：角色、权限规则、数据权限",
            "安装向导：分步完成环境检测和初始化",
            "私有化部署：支持独立部署到客户服务器"
        ],
        False, False, None, None, None, 2, None,
    ),
    (
        "aitool", "Aitool", None, "AI 工具 + 行业模块平台", "enterprise",
        "ThinkPHP 8 / MySQL / Layui",
        "基于 KeleAdmin 底座的 AI 工具箱，集成 10 个 AI 模块和多个行业垂直模块。AI 模块包括文案生成、代码助手、知识库问答、思维导图、AI 绘画等；行业模块覆盖美业、餐饮、农业、装修等领域。支持应用中心按需安装，可私有化部署。",
        [
            "AI 文案生成：多场景文案一键生成",
            "AI 代码助手：代码补全、解释、重构",
            "AI 知识库 QA：上传文档，智能问答",
            "AI 思维导图：自动生成思维导图",
            "AI 提示词绘画：文字描述生成图片",
            "AI 简历生成：智能简历模板与生成",
            "美业模块：客户记录、排班、项目销售、活动方案",
            "餐饮模块：预约管理、收入记账、员工排班",
            "农业模块：作物日程、视频脚本",
            "装修模块：朋友圈文案、排期管理",
            "RBAC 后台 + 官网 + 用户中心",
            "应用中心：按需安装扩展"
        ],
        False, False, None, None, None, 3, None,
    ),
    (
        "plantflow", "PlantFlow", "厂流", "开源工厂工作流平台（n8n + Dify 双能力）", "ai",
        "React 18 / Vite / React Flow / Express / TypeScript / PostgreSQL / Redis / Docker",
        "开源工厂工作流平台，将 n8n 的可视化工作流编排能力与 Dify 的 AI 应用能力合二为一。支持 Webhook、定时任务、企业微信/飞书消息推送，适合工厂内部自动化和 AI 应用落地。MIT 协议开源，可自由修改和商用。",
        [
            "工作流编辑器：拖拽节点、条件分支、并行执行、子工作流",
            "触发器：手动触发、对话触发、Webhook、定时 Cron、企业微信、飞书",
            "AI 对话：多轮对话、上下文记忆、工具调用",
            "知识库 RAG：文档上传、向量检索、关键词搜索",
            "Agent 工具调用：自定义工具、API 调用",
            "OpenAI 兼容 API：标准 /v1/chat/completions 接口",
            "网页聊天嵌入：一行代码嵌入网站",
            "企业微信/飞书集成：消息推送与回调",
            "执行中心：工作流运行日志、错误追踪",
            "多租户：租户隔离、权限管理",
            "审计日志：操作记录、安全追溯"
        ],
        True, True, "https://github.com/likele001/PlantFlow", "https://api.cloud.cenkor.cn/", "MIT", 1, "https://api.cloud.cenkor.cn",
    ),
    (
        "bizcloud", "商智云 BizCloud", None, "面向本地商家的 AI 自动运营 SaaS", "ai",
        "FastAPI / Vue3 / TypeScript / Element Plus / Vant / Docker",
        "面向本地实体商家的 AI 全自动运营 SaaS 平台。商家 PC、H5、平台管理三端分离部署，AI 自动生成营销内容、管理客户、分析数据，帮助商家降低运营成本。",
        [
            "商家 PC 端：商品管理、订单管理、客户管理、数据看板",
            "H5 移动端：扫码核销、移动下单、消息推送",
            "独立平台管理后台：商家审核、套餐管理、系统配置",
            "FastAPI + Celery 异步任务：后台任务自动处理",
            "讯虎虎皮椒支付：微信/支付宝支付集成",
            "AI 自动内容生成：营销文案、海报、短视频脚本",
            "客户管理：客户画像、消费记录、精准营销",
            "数据报表：销售分析、客流统计、转化率"
        ],
        False, False, None, None, None, 2, None,
    ),
    (
        "openaigw", "OpenAI 兼容聚合网关", None, "带商用计费的 OpenAI 网关", "ai",
        "Python 3.10 / FastAPI / Vue3 / SQLite",
        "对外提供标准 OpenAI 兼容接口的聚合网关，内置 Web 管理后台。支持多渠道模型映射、用户注册、余额计费、套餐管理、虎皮椒支付。适合需要将 AI 能力商业化交付的场景。",
        [
            "OpenAI 兼容接口：标准 /v1/chat/completions",
            "渠道管理：多 API Key 轮询、故障转移",
            "模型映射：自定义模型名称到实际模型的映射",
            "用户系统：注册、登录、API Key 管理",
            "余额计费：按 token 计费、余额充值",
            "套餐管理：预设套餐、自定义套餐",
            "虎皮椒支付：微信/支付宝支付集成",
            "调用日志：请求/响应记录、用量统计",
            "Web 管理后台：渠道、用户、订单、配置一站式管理"
        ],
        False, False, None, None, None, 3, None,
    ),
    (
        "lightmes", "LightMes", None, "轻量化生产管理系统", "manufacturing",
        "FastAPI / Vue3 / Element Plus / Vant4 / MySQL / Celery",
        "为中小型加工厂打造的轻量化、可快速交付的生产管理系统。相比 ThinkMES，LightMes 更轻量、部署更简单，适合快速上线的场景。支持甘特图排产、H5 扫码报工、计件工资核算。",
        [
            "产品管理：产品库、SKU 型号、批量导入",
            "工序管理：工序定义、工艺路线、工序工价",
            "生产计划：甘特图排产（可拖拽）、产能负荷分析",
            "派工管理：按技能派工、二维码标签、设备绑定",
            "扫码报工：H5 扫描任务码、合格/不良数、证据上传",
            "两级审核：班组长初审 → 质检终审",
            "计件工资：审核通过自动计薪、补贴/扣款、工资条",
            "溯源查询：一物一码全链路追溯",
            "仓储库存：入库/出库/盘点、库存预警",
            "采购管理：采购单、入库/退货、对账",
            "CRM：客户档案、联系人、销售机会",
            "ECharts 报表：产量趋势、良率分析、大屏实时刷新"
        ],
        False, False, None, None, None, 1, None,
    ),
    (
        "fettle", "Fettle", "AI 智能体", "中小企业 AI 智能体平台", "ai",
        "Go 1.22 + Gin / Python FastAPI + LangChain / Vue 3 + TypeScript / PostgreSQL + Redis + Milvus",
        "自研核心引擎的 AI 智能体自动化平台，面向中小企业提供零代码、开箱即用的智能客服、客户运营、销售跟进等能力。支持多租户、多渠道接入、流式对话、知识库 RAG。",
        [
            "AI 智能体管理：创建和管理多个 AI 智能体，个性化人设与工作流",
            "知识库 RAG：上传文档（PDF/Word/TXT），向量检索增强精确回答",
            "技能市场：内置技能 + 自定义扩展，热插拔",
            "SSE 流式对话：实时流式响应，首 token < 100ms",
            "多渠道接入：Web Widget、微信公众号、REST API、Webhook",
            "数据分析：对话分析、用量统计、趋势报告",
            "多租户架构：数据完全隔离，租户级配额控制",
            "多模型支持：通义千问、DeepSeek、OpenAI、MiniMax 等 10+ 模型"
        ],
        False, False, None, None, None, 4, "https://fettle.cenkor.cn",
    ),
    (
        "laborpack", "LaborPack", "劳务管理系统", "智慧劳务管理平台", "enterprise",
        "ThinkPHP 8 / MySQL / Tailwind CSS",
        "面向建筑劳务公司的劳务承包管理系统，实现从接单到发薪的全流程数字化管理。覆盖员工档案、班组管理、订单管理、工单派工、工作计划、班组报工、考勤打卡、薪资计算等核心业务。",
        [
            "员工与班组管理：工人档案、班组创建与成员分配，Excel 批量导入",
            "订单与工单：订单全周期管理，Kanban 看板拖拽切换状态",
            "计划排期与甘特图：可视化排期，日/周/月视图，多维度分组",
            "班组报工与审核：每日进度上报，审核通过自动生成考勤",
            "考勤与打卡：GPS 定位打卡，请假在线审批",
            "薪资计算：自动汇总考勤×日薪/时薪，个税、社保、公积金扣除",
            "电子工资条：手机端电子签名确认，银行 CSV 导出代发",
            "Dashboard 与 AI：7 张核心指标卡，AI 智能问答与排班建议"
        ],
        False, False, None, None, None, 4, None,
    ),
    (
        "cenkor-process", "CenkorProcess", "食品·流程制造 MES", "批次/配方/FEFO/CCP/CoA 一体化", "manufacturing",
        "FastAPI / Vue3 / MySQL",
        "面向食品与流程制造（批次/配方驱动）的独立 MES 产品，覆盖销售订单(MTO)与备货(MTS)→生产计划下达→批次执行→配方缩放/FEFO 领料→CCP/CIP 合规记录→CoA 放行→成品批分配发货的全流程。与离散 MES(CenkorMES) 并行，独立部署（food.mes.cenkor.cn）。",
        [
            "配方与批次：配方缩放、批次执行与过账、谱系追溯",
            "库存与效期：批次库存、FEFO 先到期先出、效期预警",
            "食品合规：CCP 关键点、CIP 清洗、温度记录、CoA 放行",
            "订单与计划：MTO/MTS 统一驱动、齐套缺料预检、计划下达自动生成批次",
            "发货：成品批→订单分配与发货",
            "付费扩展：应用中心按需安装 ext_* 扩展插件",
        ],
        False, False, None, None, None, 5, "https://food.mes.cenkor.cn",
    ),
]

DEFAULT_CASES = [
    ("智能制造", "某精密机加工企业", "引入 LightMes 后，工序报工效率提升 60%，计件工资核算自动化。", "LightMes", None, 1),
    ("本地零售", "某连锁美妆品牌", "通过商智云实现 AI 自动生成营销内容，月节省运营人力 40%。", "商智云", None, 2),
    ("开源生态", "PlantFlow 厂流", "MIT 协议开源，可私有化部署；Live demo 已在 api.cloud.cenkor.cn 上线。", "PlantFlow", "https://github.com/likele001/PlantFlow", 3),
]


async def main() -> None:
    log.info("seed.starting")
    async with AsyncSessionLocal() as db:
        # ---- 权限 ----
        for code, ptype, name in DEFAULT_PERMISSIONS:
            existing = await db.execute(select(rbac_models.Permission).where(rbac_models.Permission.code == code))
            if not existing.scalar_one_or_none():
                db.add(rbac_models.Permission(code=code, type=ptype, name=name))
        await db.commit()
        log.info("seed.permissions.done", count=len(DEFAULT_PERMISSIONS))

        # ---- 菜单（先建父级）----
        menu_by_key: dict[str, rbac_models.Menu] = {}
        # 第一遍：无 parent 的
        for key, parent_key, title, icon, path, sort in DEFAULT_MENUS:
            if parent_key is None:
                existing = await db.execute(select(rbac_models.Menu).where(rbac_models.Menu.key == key))
                m = existing.scalar_one_or_none()
                if not m:
                    m = rbac_models.Menu(key=key, title=title, icon=icon, path=path, sort=sort)
                    db.add(m)
                    await db.flush()
                menu_by_key[key] = m
        # 第二遍：有 parent 的
        for key, parent_key, title, icon, path, sort in DEFAULT_MENUS:
            if parent_key is not None:
                existing = await db.execute(select(rbac_models.Menu).where(rbac_models.Menu.key == key))
                m = existing.scalar_one_or_none()
                if not m:
                    m = rbac_models.Menu(
                        key=key, parent_id=menu_by_key[parent_key].id,
                        title=title, icon=icon, path=path, sort=sort,
                    )
                    db.add(m)
                    await db.flush()
                menu_by_key[key] = m
        await db.commit()
        log.info("seed.menus.done", count=len(DEFAULT_MENUS))

        # ---- 角色 ----
        perm_cache: dict[str, rbac_models.Permission] = {}
        for code, *_ in DEFAULT_PERMISSIONS:
            p = (await db.execute(select(rbac_models.Permission).where(rbac_models.Permission.code == code))).scalar_one()
            perm_cache[code] = p

        for code, name, desc, is_system, perms, menus in DEFAULT_ROLES:
            existing = await db.execute(select(rbac_models.Role).where(rbac_models.Role.code == code))
            role = existing.scalar_one_or_none()
            if not role:
                role = rbac_models.Role(code=code, name=name, description=desc, is_system=is_system)
                db.add(role)
                await db.flush()

            # 关联权限（幂等：先查再加）
            existing_perms = await db.execute(
                select(rbac_models.RolePermission.permission_id).where(rbac_models.RolePermission.role_id == role.id)
            )
            existing_perm_ids = {row[0] for row in existing_perms.all()}
            for pc in perms:
                pid = perm_cache[pc].id
                if pid in existing_perm_ids:
                    continue
                db.add(rbac_models.RolePermission(role_id=role.id, permission_id=pid))

            # 关联菜单（幂等）
            existing_menus = await db.execute(
                select(rbac_models.RoleMenu.menu_id).where(rbac_models.RoleMenu.role_id == role.id)
            )
            existing_menu_ids = {row[0] for row in existing_menus.all()}
            for mk in menus:
                mid = menu_by_key[mk].id
                if mid in existing_menu_ids:
                    continue
                db.add(rbac_models.RoleMenu(role_id=role.id, menu_id=mid))
        await db.commit()
        log.info("seed.roles.done", count=len(DEFAULT_ROLES))

        # ---- 用户 ----
        generated_passwords: list[tuple[str, str]] = []
        for email, username, password, nickname, is_super, role_codes in DEFAULT_USERS:
            existing = await db.execute(select(auth_models.User).where(auth_models.User.email == email))
            user = existing.scalar_one_or_none()
            if not user:
                if not password:
                    password = os.getenv(ADMIN_PASSWORD_ENV, "")
                    if not password:
                        password = _generate_admin_password()
                        generated_passwords.append((email, password))
                user = auth_models.User(
                    email=email, username=username,
                    password_hash=hash_password(password),
                    nickname=nickname, is_superuser=is_super,
                )
                db.add(user)
                await db.flush()
            for rc in role_codes:
                role = (await db.execute(select(rbac_models.Role).where(rbac_models.Role.code == rc))).scalar_one()
                # 幂等：已存在就不加
                existing_ur = await db.execute(
                    select(rbac_models.UserRole).where(
                        rbac_models.UserRole.user_id == user.id,
                        rbac_models.UserRole.role_id == role.id,
                    )
                )
                if not existing_ur.scalar_one_or_none():
                    db.add(rbac_models.UserRole(user_id=user.id, role_id=role.id))
        await db.commit()
        log.info("seed.users.done", count=len(DEFAULT_USERS))

        for email, pwd in generated_passwords:
            # 明文只在这里打印一次；不写进日志，避免口令沉淀到日志文件里
            print("\n" + "=" * 68)
            # codeql[py/clear-text-logging-sensitive-data] -- 一次性初始化 CLI：初始口令只在终端回显一次，不写日志文件；这是运维拿到初始口令的唯一途径。
            print(f"  已创建管理员：{email}")
            # codeql[py/clear-text-logging-sensitive-data] -- 同上：一次性终端回显，不落日志。
            print(f"  初始密码    ：{pwd}")
            print("  ⚠️ 此口令只显示这一次，请立即登录并修改")
            print("=" * 68 + "\n")

        # ---- 站点配置 ----
        # seed 场景没有站点上下文（CLI 脚本），初始化配置一律落在主站
        # site_id=1。多站点的其余配置由 create_site 从主站复制。
        for key, value, desc in DEFAULT_SITE_CONFIGS:
            existing = await db.get(cms_models.SiteConfig, (1, key))
            if not existing:
                db.add(
                    cms_models.SiteConfig(
                        site_id=1, key=key, value=value, description=desc
                    )
                )
        await db.commit()
        log.info("seed.site_config.done", count=len(DEFAULT_SITE_CONFIGS))

        # ---- 产品 ----
        for (slug, name, cname, tagline, line, stack, desc, features, is_flagship, is_open_source, github, demo, license, sort, website) in DEFAULT_PRODUCTS:
            existing = await db.execute(select(cms_models.Product).where(cms_models.Product.slug == slug))
            if not existing.scalar_one_or_none():
                db.add(cms_models.Product(
                    slug=slug, name=name, chinese_name=cname, tagline=tagline,
                    line=line, stack=stack, desc=desc, features=features,
                    is_flagship=is_flagship, is_open_source=is_open_source,
                    github_url=github, demo_url=demo, website_url=website,
                    license=license, sort=sort,
                ))
        await db.commit()
        log.info("seed.products.done", count=len(DEFAULT_PRODUCTS))

        # ---- 案例 ----
        for industry, name, desc, tag, href, sort in DEFAULT_CASES:
            existing = await db.execute(select(cms_models.Case).where(cms_models.Case.name == name))
            if not existing.scalar_one_or_none():
                db.add(cms_models.Case(industry=industry, name=name, desc=desc, tag=tag, href=href, sort=sort))
        await db.commit()
        log.info("seed.cases.done", count=len(DEFAULT_CASES))

        # ---- 应用中心：默认安装 CMS ----
        from datetime import datetime

        from cenkor_admin.apps.cms.manifest import MANIFEST as CMS_MANIFEST
        from cenkor_admin.apps.system.models import InstalledApp

        cms_app = await db.get(InstalledApp, CMS_MANIFEST.key)
        if not cms_app:
            db.add(InstalledApp(
                key=CMS_MANIFEST.key,
                name=CMS_MANIFEST.name,
                version=CMS_MANIFEST.version,
                status="installed",
                installed_at=datetime.now(UTC),
            ))
            await db.commit()
            log.info("seed.apps.cms.installed")

        # ---- 应用中心：官方应用自动上架（商店目录）----
        # 「应用中心 → 商店」的数据来自 app_submissions ⨝ app_developers，而公开仓库里
        # 这两张表**没有任何种子数据**（公开迁移只建表、seed 也不写）→ 全新部署商店恒为 0。
        # 这里用「Cenkor 官方」开发者把**本地已带 manifest 的应用**补一条 installed 上架记录：
        #   - 这些应用本地已有源码，前端 storeInstall() 检测到 app_key 在本地会直接走
        #     系统安装（/system/apps/{key}/install），**不解压 ZIP** → file_path 允许为空；
        #   - 幂等：按唯一约束 (app_key, version) 判重，源码 bump 版本后自动补新记录；
        #   - 仍闭源的商业应用（crm/erp/mes/workflow）不在开源仓库里，自然不会被上架；
        #     payment / commerce 自 v0.5.11 起随仓开源，会正常纳入上架记录。
        try:
            import dataclasses
            from datetime import datetime

            from cenkor_admin.apps.system.app_registry import scan_app_manifests
            from cenkor_admin.apps.system.store_models import AppSubmission, Developer

            manifests = scan_app_manifests()
            admin_user = (
                await db.execute(
                    select(auth_models.User)
                    .where(auth_models.User.is_superuser.is_(True))
                    .order_by(auth_models.User.id)
                )
            ).scalars().first()
            if admin_user is None:  # 极端情况：没有任何超级管理员
                admin_user = (
                    await db.execute(select(auth_models.User).order_by(auth_models.User.id))
                ).scalars().first()

            if manifests and admin_user is not None:
                dev = (
                    await db.execute(select(Developer).where(Developer.user_id == admin_user.id))
                ).scalar_one_or_none()
                if dev is None:
                    dev = Developer(
                        user_id=admin_user.id,
                        display_name="Cenkor 官方",
                        description="平台官方应用，随平台源码分发，无需另行注册开发者账号。",
                        status="active",
                    )
                    db.add(dev)
                    await db.flush()

                listed = 0
                for key, mf in manifests.items():
                    dup = (
                        await db.execute(
                            select(AppSubmission.id).where(
                                AppSubmission.app_key == key,
                                AppSubmission.version == mf.version,
                            )
                        )
                    ).scalar_one_or_none()
                    if dup:
                        continue
                    db.add(AppSubmission(
                        developer_id=dev.id,
                        app_key=key,
                        name=mf.name,
                        version=mf.version,
                        description=mf.description or "",
                        icon=mf.icon or "📦",
                        category=mf.category or "system",
                        manifest_data=dataclasses.asdict(mf),
                        status="installed",
                        reviewed_by=admin_user.id,
                        reviewed_at=datetime.now(UTC),
                        review_note="平台内置应用（本地已有源码），随源码分发自动上架",
                    ))
                    listed += 1
                await db.commit()
                log.info(
                    "seed.store.done",
                    developer=dev.display_name,
                    listed=listed,
                    manifests=len(manifests),
                )
        except Exception as e:
            # 商店上架失败不该拖垮整个 seed（老库可能还没跑迁移）
            await db.rollback()
            log.warning("seed.store.failed", error=str(e))

    await async_engine.dispose()
    log.info("seed.done")


if __name__ == "__main__":
    asyncio.run(main())
