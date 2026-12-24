"""API 路由聚合 — 核心路由手动注册 + App 路由自动发现"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from pathlib import Path

from fastapi import APIRouter, Depends
from structlog import get_logger

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.api.v1 import dashboard as dashboard_module
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.auth.api_key_router import router as api_key_router
from cenkor_admin.apps.auth.router import router as auth_router
from cenkor_admin.apps.auth.schemas import UserBrief
from cenkor_admin.apps.cms.ads_public_router import router as ads_public_router
from cenkor_admin.apps.cms.ads_router import router as ads_router
from cenkor_admin.apps.cms.ai.router import router as cms_ai_router
from cenkor_admin.apps.cms.content_engine_router import router as content_engine_router
from cenkor_admin.apps.cms.entry_links_router import router as cms_entry_links_router
from cenkor_admin.apps.cms.home_blocks_router import router as cms_home_blocks_router
from cenkor_admin.apps.cms.mcp.router import router as cms_mcp_router
from cenkor_admin.apps.cms.product_ai_router import router as cms_product_ai_router
from cenkor_admin.apps.cms.public_router import router as cms_public_router
from cenkor_admin.apps.cms.rbac_guard import cms_permission_guard
from cenkor_admin.apps.cms.router import router as cms_router
from cenkor_admin.apps.cms.sensitive_router import router as cms_sensitive_router
from cenkor_admin.apps.cms.site_plan_router import router as cms_site_plan_router
from cenkor_admin.apps.cms.site_router import router as cms_site_router

# 站点监控是商业闭源模块，公开包中没有它
try:
    from cenkor_admin.apps.monitor.router import router as monitor_router
except (ImportError, ModuleNotFoundError):
    monitor_router = None  # type: ignore[assignment]
from cenkor_admin.apps.cms.ab_router import router as cms_ab_router
from cenkor_admin.apps.cms.bulk_edit_router import router as cms_bulk_edit_router
from cenkor_admin.apps.cms.export_router import router as cms_delivery_router
from cenkor_admin.apps.cms.seo_push_router import router as cms_seo_push_router
from cenkor_admin.apps.cms.template_router import router as template_router
from cenkor_admin.apps.cms.theme_asset_router import router as cms_theme_asset_router
from cenkor_admin.apps.cms.theme_market_router import router as theme_market_router
from cenkor_admin.apps.cms.url_rules_router import router as cms_url_rules_router
from cenkor_admin.apps.cms.widget_router import router as cms_widget_router
from cenkor_admin.apps.notification.router import router as notification_router
from cenkor_admin.apps.portal.admin_router import router as portal_admin_router
from cenkor_admin.apps.portal.router import router as portal_router
from cenkor_admin.apps.rbac.router import router as rbac_router
from cenkor_admin.apps.system.developer_docs_router import router as developer_docs_router
from cenkor_admin.apps.system.router import public_router as system_public_router
from cenkor_admin.apps.system.router import router as system_router
from cenkor_admin.apps.system.webhook_router import router as webhook_router
from cenkor_admin.core.hooks_router import router as hooks_router

log = get_logger(__name__)

api_v1_router = APIRouter()

# ============================================================
# 公开接口
# ============================================================
api_v1_router.include_router(cms_public_router, prefix="/public", tags=["public"])
# 主题静态资源（assets/*.css / *.js）。严格 CSP 禁内联脚本后，
# 脚本只能由这里对外提供；前缀与 csp.THEME_ASSET_PREFIX 必须一致。
api_v1_router.include_router(cms_theme_asset_router, prefix="/public", tags=["public"])
# widget 宿主页（iframe 沙箱里那一层文档）。响应头自带 sandbox 指令，
# 顶层直接打开也一样受限；不要给它加 X-Frame-Options，否则 opaque origin 下会被拒嵌。
api_v1_router.include_router(cms_widget_router, prefix="/public", tags=["public"])
api_v1_router.include_router(portal_router, prefix="/public/portal", tags=["portal"])
# SSO 授权跳转与回调必须匿名（理由见 apps/sso/router.py 顶部注释）
from cenkor_admin.apps.sso.router import public_router as sso_public_router

api_v1_router.include_router(sso_public_router, prefix="/public/sso", tags=["sso"])
# M4·P3：评论 & 表单 公共接口
from cenkor_admin.apps.comments.public_router import router as comments_public_router
from cenkor_admin.apps.forms.public_router import router as forms_public_router

api_v1_router.include_router(comments_public_router, prefix="/public", tags=["comments"])
api_v1_router.include_router(forms_public_router, prefix="/public", tags=["forms"])
# M3·P2：Builder 页面公共接口
from cenkor_admin.apps.builder.public_router import router as builder_public_router

api_v1_router.include_router(builder_public_router, prefix="/public", tags=["builder"])
# 埋点采集：公开接口，勿加鉴权依赖（访客浏览器直接上报）
from cenkor_admin.apps.cms.tracking_router import router as cms_tracking_router

api_v1_router.include_router(cms_tracking_router, prefix="/public", tags=["tracking"])
# 广告公开接口：按坑位 code 取创意 + 曝光/点击上报（访客浏览器直接调用，勿加鉴权）
api_v1_router.include_router(ads_public_router, prefix="/public", tags=["ads-public"])

# CMS 兜底路由（按后台配置的 URL 规则反解地址）注册在本文件末尾，
# 见文件底部：/{full_path:path} 是通配路由，必须先注册完所有 /public 子路由。

# ============================================================
# 页面渲染前缀 /page
# ============================================================
# 为什么要有这个独立前缀：
#
# nginx 把站点上「静态文件没命中」的任意路径转发回后端，让后端按后台配置的
# URL 规则反解。以前它转发到 /api/v1/public$uri —— 那是 JSON 接口的地盘，
# 一旦用户把某条内容的地址配成 /site、/news、/products、/search 这类名字，
# 转发过去就会撞上同名 JSON 接口：浏览器拿到一段 JSON，状态码 200，
# 页面渲染彻底错乱，而且日志里一条错都看不到（那本来就是合法接口）。
#
# 所以页面渲染单独占一个前缀 /api/v1/page —— 里面只有页面路由和兜底反解，
# 不跟任何 JSON 接口抢名字。官网静态站读 JSON 仍然走 /api/v1/public。
from cenkor_admin.apps.cms.cms_page_router import router as cms_page_router
from cenkor_admin.apps.member.pages import router as member_pages_router

# 会员页面必须排在 cms_page_router 之前：后者带有 {full_path:path} 兜底路由，
# 先注册兜底会把 /page/login、/page/account 全部吃掉。
api_v1_router.include_router(member_pages_router, prefix="/page", tags=["member-page"])
api_v1_router.include_router(cms_page_router, prefix="/page", tags=["page"])


# ============================================================
# 鉴权
# ============================================================
api_v1_router.include_router(auth_router, prefix="/auth", tags=["auth"])

# ============================================================
# 核心平台路由（受保护）
# ============================================================
api_v1_router.include_router(
    dashboard_module.router, prefix="/dashboard", tags=["dashboard"],
    dependencies=[Depends(get_current_user)],
)
api_v1_router.include_router(
    notification_router, prefix="/notifications", tags=["notifications"],
    dependencies=[Depends(get_current_user)],
)
api_v1_router.include_router(
    api_key_router, prefix="/api-keys", tags=["api-keys"],
    dependencies=[Depends(get_current_user)],
)

# 正文内链管理（统计 / 列表 / 删除 / 补建）
api_v1_router.include_router(
    cms_entry_links_router, prefix="/cms", tags=["cms-entry-links"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 旧 CMS 路由（优先注册，避免被 V2 覆盖）
api_v1_router.include_router(
    cms_router, prefix="/cms", tags=["cms"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 首页区块装修
api_v1_router.include_router(
    cms_home_blocks_router, prefix="/cms", tags=["cms-home-blocks"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 广告位管理（坑位 / 创意 CRUD），内部路由为 /slots、/creatives，统一挂 /cms/ads
api_v1_router.include_router(
    ads_router, prefix="/cms/ads", tags=["cms-ads"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# CMS AI 能力（对话式建模 / AI 起草 / 翻译 / SEO / 语义检索）
api_v1_router.include_router(
    cms_ai_router, prefix="/cms", tags=["cms-ai"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 站点管理（多站点 / 站群）：本 router 内部 bypass 站点过滤，自身要跨站
api_v1_router.include_router(
    cms_site_router, prefix="/cms", tags=["cms-sites"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 建站方案编排（需求 → 栏目+选题 → 确认 → 执行）
api_v1_router.include_router(
    cms_site_plan_router, prefix="/cms", tags=["cms-site-plans"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 敏感词库（block 拦截提交 / warn 审核提示）
api_v1_router.include_router(
    cms_sensitive_router, prefix="/cms", tags=["cms-sensitive"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 产品内容专用链路（文案 / 参数亮点 / TDK）
api_v1_router.include_router(
    cms_product_ai_router, prefix="/cms", tags=["cms-product-ai"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 批量编辑（TDK / 品牌词替换 / 外链体检）
api_v1_router.include_router(
    cms_bulk_edit_router, prefix="/cms", tags=["cms-bulk-edit"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 收录推送（IndexNow / 百度）
api_v1_router.include_router(
    cms_seo_push_router, prefix="/cms", tags=["cms-seo-push"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 页面级 A/B
api_v1_router.include_router(
    cms_ab_router, prefix="/cms", tags=["cms-ab"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 静态包导出 / CDN 刷新
api_v1_router.include_router(
    cms_delivery_router, prefix="/cms", tags=["cms-delivery"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
# 站点监控（可用性巡检 + 企微/钉钉告警）—— 闭源模块，未安装则整块跳过
if monitor_router is not None:
    api_v1_router.include_router(
        monitor_router, tags=["monitor"],
        dependencies=[Depends(get_current_user)],
    )
# CMS MCP（Agent 接入）：鉴权走 MCP_API_KEY，绝不能套登录依赖，否则 Agent 进不来
# 站点会员中心：公开 API（Cookie 身份）+ 后台管理 API
from cenkor_admin.apps.member.admin_router import router as member_admin_router
from cenkor_admin.apps.member.page_actions import router as member_page_actions_router
from cenkor_admin.apps.member.posts_router import router as member_posts_router
from cenkor_admin.apps.member.public_router import router as member_public_router

api_v1_router.include_router(member_public_router, prefix="/member", tags=["member"])
api_v1_router.include_router(member_posts_router, prefix="/member", tags=["member-posts"])
api_v1_router.include_router(
    member_page_actions_router, prefix="/member/page", tags=["member-page"],
    include_in_schema=False,
)
api_v1_router.include_router(
    member_admin_router, prefix="/cms/member-admin", tags=["member-admin"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)

api_v1_router.include_router(cms_mcp_router, prefix="/cms", tags=["cms-mcp"])
api_v1_router.include_router(
    rbac_router, prefix="/rbac", tags=["rbac"],
    dependencies=[Depends(get_current_user)],
)
api_v1_router.include_router(
    system_router, prefix="/system", tags=["system"],
    dependencies=[Depends(get_current_user)],
)
api_v1_router.include_router(
    developer_docs_router, prefix="", tags=["developer-docs"],
    dependencies=[Depends(get_current_user)],
)

# 系统公开路由（无需鉴权）— 供前端 PluginManager 在未登录时也能加载插件列表
api_v1_router.include_router(
    system_public_router, prefix="/system", tags=["system-public"],
)

# CRM 对外 Open API（API Key 鉴权，无需 JWT）— 供外部 ES/ERP 系统对接
try:
    from cenkor_admin.apps.crm.routers.openapi_router import router as crm_openapi_router
    api_v1_router.include_router(crm_openapi_router, prefix="/crm-open", tags=["crm-open"])
except Exception as e:
    log.warning("crm.openapi_mount_failed", error=str(e))

# 插件框架：已注册钩子内省（受保护）
api_v1_router.include_router(
    hooks_router, prefix="/system", tags=["hooks"],
    dependencies=[Depends(get_current_user)],
)

# M3·P2：Webhook 订阅 & URL 重定向管理（受保护）
api_v1_router.include_router(
    webhook_router, prefix="/system", tags=["webhooks-redirects"],
    dependencies=[Depends(get_current_user)],
)

# V2 内容引擎
api_v1_router.include_router(
    content_engine_router, prefix="/cms", tags=["content-engine"],
    dependencies=[Depends(get_current_user)],
)
# URL 伪静态规则管理（站点默认规则 / 预览 / 冲突检测 / 存档）
api_v1_router.include_router(
    cms_url_rules_router, prefix="/cms", tags=["cms-url-rules"],
    dependencies=[Depends(get_current_user)],
)
# GraphQL（M2·P1 2.1，受保护；REST 并存）
try:
    from cenkor_admin.apps.cms.graphql import graphql_router
    api_v1_router.include_router(
        graphql_router, prefix="/cms", tags=["graphql"],
        dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
    )
except Exception as e:
    import structlog
    structlog.get_logger().warning("graphql.mount_failed", error=str(e))
api_v1_router.include_router(
    template_router, prefix="/cms", tags=["templates"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)
api_v1_router.include_router(
    theme_market_router, prefix="/cms", tags=["theme-market"],
    dependencies=[Depends(get_current_user), Depends(cms_permission_guard)],
)

# Portal 后台管理
api_v1_router.include_router(
    portal_admin_router, prefix="/portal-admin", tags=["portal-admin"],
    dependencies=[Depends(get_current_user)],
)


# ============================================================
# App 路由自动发现
# ============================================================
# 扫描所有已安装 App 的 router.py，自动挂载到 /{app_key}/
# 开发者只需在 manifest 中声明 api_prefix（默认取 app key）

def _app_router_is_registered(app_key: str) -> bool:
    prefix = f"/{app_key}"
    return any(getattr(r, 'path', '') == prefix for r in api_v1_router.routes)


def _clear_app_module_cache(app_key: str) -> None:
    """安装/更新 App 后仅清除 router 模块缓存，避免 models 重复注册。"""
    for name in (
        f"cenkor_admin.apps.{app_key}.router",
        f"app_routers.{app_key}.router",
    ):
        sys.modules.pop(name, None)


def _load_app_router_module(app_key: str, router_file: Path, *, external: bool = False):
    """加载 App 的 router 模块。"""
    if not external:
        try:
            return importlib.import_module(f"cenkor_admin.apps.{app_key}.router")
        except (ImportError, ModuleNotFoundError):
            pass

    spec = importlib.util.spec_from_file_location(
        f"app_routers.{app_key}.router", router_file
    )
    if not spec or not spec.loader:
        return None
    module = importlib.util.module_from_spec(spec)
    # 必须先登记 sys.modules 再 exec：pydantic 2.11+ 按 cls.__module__ 反查命名空间，
    # 外置 App 的 router 普遍写 `from __future__ import annotations`，不登记则模型停在
    # 「待补全」，直到 /api/docs 或首次请求体校验才炸 class not fully defined。
    # _clear_app_module_cache 与本函数共用键名，卸载/更新时成对回收。
    name = f"app_routers.{app_key}.router"
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)  # 半个模块留在 sys.modules 更糟
        raise
    return module


def app_enabled_dependency(app_key: str):
    """构造「App 必须处于启用状态」的 FastAPI 依赖。

    停用应用后其下所有 API 一律 403，启用即时恢复。启用状态带 TTL 缓存
    （见 ``app_registry.is_app_enabled``），不会造成每请求查库。
    用独立 session，避免依赖与 endpoint 共用会话引发并发冲突。
    """

    async def _require_enabled() -> None:
        from fastapi import HTTPException

        from cenkor_admin.apps.system.app_registry import is_app_enabled
        from cenkor_admin.core.db import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            if not await is_app_enabled(session, app_key):
                raise HTTPException(status_code=403, detail=f"应用已停用：{app_key}")

    return _require_enabled


def _within(root: str, target: Path) -> bool:
    """判断 target 是否严格落在 root 之内（两者均须为 realpath 后的绝对路径）。

    不用 ``str(target).startswith(root)``：那是裸前缀比较，``/x/apps`` 会把
    ``/x/apps_evil`` 误判为子路径，等于留了个兄弟目录穿越口子。
    用 commonpath 做「按路径段」比较，并且 target == root 也算不通过。
    """
    try:
        common = os.path.commonpath([root, str(target)])
    except ValueError:
        # 不同盘符 / 相对与绝对混用，commonpath 会抛 ValueError
        return False
    return common == root and str(target) != root


# ============================================================
# App 公开路由自动挂载：apps/<key>/public_router.py → /public/<key>（免登录）
# ============================================================
# 约定：App（含商店安装的闭源商业应用，如 mall 的前台商品/购物车/下单/AI 导购接口）
# 只要带 public_router.py 并暴露 router，就自动挂到 /public/<key>，无需在底座手工 include。
# 必须排在文件末尾的 CMS 兜底路由（/{full_path:path}）之前，否则会被通配路由吃掉。
# 已在上方手工挂载（前缀不是 /public/<key> 或带了额外依赖）的 App 跳过，避免重复注册。
_PUBLIC_ROUTER_MANUAL_APPS = {"builder", "cms", "comments", "forms", "member", "payment"}


def _iter_app_dirs():
    """遍历内置与外置 App 目录（同名以内置优先，与 apps/__init__.py 的 __path__ 顺序一致）。"""
    from cenkor_admin import apps as apps_pkg

    bases = [Path(p) for p in apps_pkg.__path__]
    ext = Path(apps_pkg.__path__[0]).parent.parent / "apps"
    if ext.is_dir() and ext not in bases:
        bases.append(ext)
    seen: set[str] = set()
    for base in bases:
        if not base.is_dir():
            continue
        for item in sorted(base.iterdir()):
            if item.name.startswith("_") or not item.is_dir() or item.name in seen:
                continue
            seen.add(item.name)
            yield item


def register_app_public_router(app_key: str) -> bool:
    """挂载单个 App 的 public_router 到 /public/{app_key}（幂等，可在安装后动态调用）。

    动态 include 的路由默认追加在 api_v1_router.routes 末尾，会排在 CMS 兜底通配路由
    ``/{full_path:path}`` 之后而永远匹配不到；这里把新增路由整体移到兜底路由之前。
    """
    if app_key in _PUBLIC_ROUTER_MANUAL_APPS:
        return False
    prefix = f"/public/{app_key}"
    for r in api_v1_router.routes:
        rp = getattr(r, "path", "")
        if rp == prefix or rp.startswith(prefix + "/"):
            return True
    public_file = None
    for item in _iter_app_dirs():
        if item.name == app_key and (item / "public_router.py").exists():
            public_file = item / "public_router.py"
            break
    if public_file is None:
        return False
    try:
        importlib.invalidate_caches()
        mod = importlib.import_module(f"cenkor_admin.apps.{app_key}.public_router")
        router_obj = getattr(mod, "router", None)
        if router_obj is None:
            return False
        before = len(api_v1_router.routes)
        api_v1_router.include_router(router_obj, prefix=prefix, tags=[f"{app_key}-public"])
        new_routes = api_v1_router.routes[before:]
        if not new_routes:
            return True
        fallback_idx = next(
            (i for i, r in enumerate(api_v1_router.routes[:before])
             if "{full_path:path}" in getattr(r, "path", "")),
            None,
        )
        if fallback_idx is not None:
            del api_v1_router.routes[before:]
            for offset, route in enumerate(new_routes):
                api_v1_router.routes.insert(fallback_idx + offset, route)
        log.info("app.public_route_registered", key=app_key, prefix=prefix)
        return True
    except Exception as exc:
        log.warning("app.public_route_register_failed", key=app_key, error=str(exc))
        return False


def _mount_public_app_routers() -> None:
    """启动时扫描所有带 public_router.py 的 App 并挂载（必须在 CMS 兜底路由注册前调用）。"""
    for item in list(_iter_app_dirs()):
        if item.name in _PUBLIC_ROUTER_MANUAL_APPS:
            continue
        if (item / "public_router.py").exists():
            register_app_public_router(item.name)


def register_app_router(app_key: str) -> bool:
    """动态注册单个 App 路由（商店安装后无需重启）。"""
    from cenkor_admin import apps as apps_pkg

    apps_dir = Path(apps_pkg.__path__[0])
    # 路径注入防御（CodeQL py/path-injection）：realpath 包含性校验，
    # 下游统一使用净化后的 router_file。
    apps_root = os.path.realpath(apps_dir)
    router_file = Path(os.path.realpath(os.path.join(apps_root, app_key, "router.py")))
    if not _within(apps_root, router_file):
        return False
    external = False
    if not router_file.exists():
        external_dir = apps_dir.parent.parent / "apps"
        ext_root = os.path.realpath(external_dir)
        router_file = Path(os.path.realpath(os.path.join(ext_root, app_key, "router.py")))
        if not _within(ext_root, router_file):
            return False
        if not router_file.exists():
            return False
        external = True

    if _app_router_is_registered(app_key):
        return True

    _clear_app_module_cache(app_key)
    try:
        module = _load_app_router_module(app_key, router_file, external=external)
        if module is None or not hasattr(module, "router"):
            log.warning("app.route_register_no_router", key=app_key)
            return False

        prefix = f"/{app_key}"
        # 收费应用：manifest 声明 license_required=True 时，未激活授权一律 402。
        # 只在需要授权时挂载，免费应用不额外查一次库。
        from cenkor_admin.core.licensing import is_license_required, require_app_license

        license_deps = (
            [Depends(require_app_license(app_key))] if is_license_required(app_key) else []
        )
        api_v1_router.include_router(
            module.router,
            prefix=prefix,
            tags=[app_key],
            dependencies=[
                Depends(get_current_user),
                Depends(app_enabled_dependency(app_key)),
                *license_deps,
                # cms 在上方已手动注册过一份（保留是为了让旧路由优先于 V2 匹配），
                # 自动发现这里会 getattr 到同名模块并再 import 一次，形成同路径两份。
                # 两份都必须挂守卫，否则「谁先注册谁生效」就成了隐式安全边界。
                *([Depends(cms_permission_guard)] if app_key == "cms" else []),
            ],
        )
        log.info("app.route_registered", key=app_key, prefix=prefix)
        # 商店安装的应用（含闭源商业应用）同时挂载前台公开路由 /public/<key>，无需重启
        register_app_public_router(app_key)
        return True
    except Exception as exc:
        log.warning("app.route_register_failed", key=app_key, error=str(exc))
        return False


def _auto_register_app_routers() -> None:
    """扫描 App 目录下所有 router.py，自动注册到 API 路由。"""
    from cenkor_admin import apps as apps_pkg
    apps_dir = Path(apps_pkg.__path__[0])
    _discover_and_register(apps_dir)

    external_dir = apps_dir.parent.parent / "apps"
    if external_dir.exists():
        _discover_and_register(external_dir)


def register_app_template_tags(
    app_key: str, *, path: Path | None = None
) -> bool:
    """发现并注册 App 的模板标签：``apps/<key>/template_tags.py``。

    文件里声明两个 dict 即可，其余交给框架：

        FUNCTIONS = {"my_widget": fn}   # fn(ctx, *args, **kwargs)
        FILTERS   = {"my_price": fn}    # fn(value, *args)

    与路由的差别：模板标签没有「一次请求」可以挂依赖守卫，所以注册进来就全局可用。
    停用 App **不会**自动摘掉标签，卸载时由调用方显式
    ``unregister_template_api(app_key)``。模块不存在 / 加载失败一律返回 False，
    不抛异常 —— 闭源 App 在核心包里缺失属于正常情况，不该拖垮启动。
    """
    from cenkor_admin.core.jinja_env import register_template_api

    if path is None:
        found = _resolve_app_file(app_key, "template_tags.py")
        if found is None:
            return False
        path = found
    if not path.exists():
        return False

    name = f"app_template_tags.{app_key}"
    sys.modules.pop(name, None)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            log.warning("app.template_tags_no_spec", key=app_key)
            return False
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)  # 半个模块留在 sys.modules 更糟
            raise
    except Exception as exc:
        log.warning("app.template_tags_failed", key=app_key, error=str(exc))
        return False

    functions = getattr(module, "FUNCTIONS", None) or {}
    filters = getattr(module, "FILTERS", None) or {}
    if not isinstance(functions, dict) or not isinstance(filters, dict):
        log.warning(
            "app.template_tags_bad_shape",
            key=app_key,
            hint="FUNCTIONS / FILTERS 必须是 dict（name -> callable）",
        )
        return False

    result = register_template_api(app_key, functions=functions, filters=filters)
    return bool(result["functions"] or result["filters"])


def _resolve_app_file(app_key: str, filename: str) -> Path | None:
    """在核心 apps/ 与外置 src/apps/ 里找 App 内的文件。"""
    from cenkor_admin import apps as apps_pkg

    apps_dir = Path(apps_pkg.__path__[0])
    for base in (apps_dir, apps_dir.parent.parent / "apps"):
        candidate = base / app_key / filename
        if candidate.exists():
            return candidate
    return None


def _discover_and_register(apps_dir: Path) -> None:
    """扫描单个 App 目录，注册路由与模板标签。"""
    for item in sorted(apps_dir.iterdir()):
        if item.name.startswith("_") or not item.is_dir():
            continue
        has_router = (item / "router.py").exists()
        has_tags = (item / "template_tags.py").exists()
        if not (has_router or has_tags):
            continue
        if has_router:
            register_app_router(item.name)
        if has_tags:
            register_app_template_tags(item.name, path=item / "template_tags.py")


_auto_register_app_routers()


# ============================================================
# 应用商店路由（不受 /system 的 admin-only 限制）
# ============================================================
from cenkor_admin.apps.system.store_router import router as store_router

api_v1_router.include_router(store_router, prefix="/store", tags=["app-store"])

# 核心平台版本 / 升级检查（latest 公开，check 需登录）
from cenkor_admin.apps.system.release_router import router as release_router

api_v1_router.include_router(release_router, prefix="/release", tags=["release"])

# 生态交易层（定价 / 订单 / 授权 / 云端安装）—— 随仓开源（MIT）。
# 源码在 cenkor_admin/apps/commerce/。仍保留 ImportError 兜底：
# 裁剪部署（只要平台、不要交易层）时照样能正常启动。
try:
    from cenkor_admin.apps.commerce.commerce_router import router as commerce_router
    api_v1_router.include_router(commerce_router, prefix="/store", tags=["app-commerce"])
except Exception as e:
    log.warning("commerce.mount_skipped", error=str(e))

# 应用市场云端绑定（实例 ↔ 官方账号）：与 commerce 同目录，随仓开源。
# 客户实例用它「连接 Cenkor 账号 / 浏览官方市场 / 拉取已购并安装」。
try:
    from cenkor_admin.apps.commerce.cloud_router import router as cloud_router
    api_v1_router.include_router(cloud_router, prefix="/store", tags=["app-cloud"])
except Exception as e:
    log.warning("cloud.mount_skipped", error=str(e))

# 支付中心公开路由（第三方回调 / 收银台 / 状态轮询，免鉴权）
# 随仓开源（MIT），源码在 cenkor_admin/apps/payment/。
# 保留 ImportError 兜底：裁剪部署（不要支付能力）时照样能正常启动。
try:
    from cenkor_admin.apps.payment.public_router import router as payment_public_router
    api_v1_router.include_router(
        payment_public_router, prefix="/public/payment", tags=["payment-public"],
    )
except Exception as e:
    log.warning("payment.mount_skipped", error=str(e))

_mount_public_app_routers()

# ============================================================
# /me
# ============================================================
@api_v1_router.get("/auth/me", response_model=UserBrief, tags=["auth"])
async def me(user: auth_models.User = Depends(get_current_user)):
    """当前用户信息（含权限 + 菜单）"""
    from cenkor_admin.apps.auth.router import _build_user_brief
    return _build_user_brief(user)


# ============================================================
# CMS 兜底路由（按后台配置的 URL 规则反解地址）
# ⚠️ 必须放在所有 /public 子路由**之后**：/{full_path:path} 是通配路由，
# 排在前面会把 /public/comments、/public/forms、/public/track、/public/lp/*
# /public/payment/* 全吃掉（表现为接口返回 CMS 的 HTML 404，且日志里一条
# ERROR 都没有）。所以放在本文件最末尾注册。
from cenkor_admin.apps.cms.cms_fallback_router import router as cms_fallback_router

api_v1_router.include_router(cms_fallback_router, prefix="/public", tags=["public"])
