"""应用商店 API"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user, require_permission
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.portal import models as portal_models
from cenkor_admin.apps.portal.auth import PORTAL_JWT_ISSUER, decode_portal_token, is_portal_token
from cenkor_admin.apps.system import pricing_bridge, pricing_rules, store_models
from cenkor_admin.apps.system.models import InstalledApp
from cenkor_admin.apps.system.showcase_meta import SHOWCASE
from cenkor_admin.apps.system.versioning import ver_gt, ver_tuple
from cenkor_admin.core import hooks
from cenkor_admin.core.db import get_db
from cenkor_admin.core.security import decode_token
from cenkor_admin.core.site_scope import current_site_id
from cenkor_admin.core.storage import s3

log = structlog.get_logger()
router = APIRouter()
security = HTTPBearer(auto_error=False)

APPS_DIR = Path(__file__).resolve().parent.parent
# 外置应用目录：`cenkor_admin/apps/__init__.py` 把它追加进包的 ``__path__``，
# 于是 `import cenkor_admin.apps.<key>` 在两处都能解析到同名应用。
EXTERNAL_APPS_DIR = APPS_DIR.parent.parent / "apps"
UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent.parent / "uploads" / "apps"
# 前端静态资源目录（与 main.py 中的挂载点一致）
FRONTEND_STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "static" / "apps"

# 上传与解压安全上限（防超大包 / zip bomb / 路径穿越写出目标目录）
MAX_APP_UPLOAD_BYTES = 200 * 1024 * 1024      # 上传压缩包 ≤ 200MB
MAX_ZIP_ENTRIES = 10_000                       # ZIP 内条目数上限
MAX_ZIP_FILE_SIZE = 200 * 1024 * 1024          # 单文件解压后 ≤ 200MB
MAX_ZIP_TOTAL_SIZE = 1024 * 1024 * 1024        # 解压总大小 ≤ 1GB


async def require_portal_or_admin(
    creds: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """支持 portal token 或 admin token 的鉴权"""
    from fastapi.security import HTTPBearer
    HTTPBearer(auto_error=False)

    if not creds or not creds.credentials:
        raise HTTPException(401, "未提供认证信息")

    # 尝试 admin token
    try:
        payload = decode_token(creds.credentials)
        if payload.get("type") == "access" and not is_portal_token(payload):
            user_id = int(payload["sub"])
            user = await db.get(auth_models.User, user_id)
            if user and user.status == "active":
                return {"user_type": "admin", "user_id": user_id, "user": user}
    except Exception:
        pass

    # 尝试 portal token
    try:
        portal_payload = decode_portal_token(creds.credentials)
        if portal_payload.get("iss") == PORTAL_JWT_ISSUER and portal_payload.get("type") == "access":
            user_id = int(portal_payload["sub"])
            user = await db.get(portal_models.PortalUser, user_id)
            if user and user.status == "active" and not user.deleted_at:
                return {"user_type": "portal", "user_id": user_id, "user": user}
    except Exception:
        pass

    raise HTTPException(401, "Token 无效")


# ============================================================
# 开发者管理
# ============================================================

@router.get("/developers", response_model=dict[str, Any])
async def list_developers(
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(require_permission("rbac:role:read")),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    stmt = select(store_models.Developer).order_by(store_models.Developer.id.desc())
    count = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    items = (await db.execute(stmt)).scalars().all()
    return {
        "items": [
            {"id": d.id, "user_id": d.user_id, "display_name": d.display_name,
             "description": d.description, "website": d.website, "status": d.status,
             "created_at": d.created_at.isoformat() if d.created_at else None}
            for d in items
        ],
        "total": count,
    }


@router.post("/developers", status_code=201)
async def register_developer(
    body: dict,
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    user_id = auth["user_id"]

    existing = (await db.execute(
        select(store_models.Developer).where(store_models.Developer.user_id == user_id)
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "已注册为开发者")

    user = auth["user"]
    dev = store_models.Developer(
        user_id=user_id,
        display_name=body.get("display_name") or getattr(user, "nickname", None) or getattr(user, "username", ""),
        description=body.get("description"),
        website=body.get("website"),
    )
    db.add(dev)
    await db.commit()
    await db.refresh(dev)
    return {"id": dev.id, "display_name": dev.display_name}


# ============================================================
# 公开商店目录（无需鉴权，仅展示已审核通过的最新版）
# ============================================================

CATEGORY_LABELS: dict[str, str] = {
    # 平台通用
    "business": "业务应用",
    "productivity": "效率工具",
    "content": "内容管理",
    "system": "系统扩展",
    "ai": "AI 能力",
    # MES / 工业域
    "production": "生产管理",
    "equipment": "设备管理",
    "quality": "质量管理",
    "warehouse": "仓储物流",
    "purchase": "采购供应",
    "sales": "销售营销",
    "finance": "财务金融",
}
CATEGORY_ORDER = [
    "business", "production", "equipment", "quality", "warehouse",
    "purchase", "sales", "finance", "ai", "productivity", "content", "system",
]

# 允许接收应用提交的产品（= 有可安装宿主的产品线）。product 只负责「归属哪个产品 / 分发隔离」，
# 与门户 cms 的营销产品目录（thinkmes/aisaas/...）解耦；新增产品线须同步此处与前端 products 下拉。
ALLOWED_PRODUCTS = {"cenkor-admin", "cenkormes", "lightmes", "cenkor-process", "cenkor-scenic"}
# 应用开发方式（交付安装目标）：
#   platform   平台内置应用（装进 cenkor-admin 自身，包内含 manifest.py + __init__.py）
#   extension  产品扩展插件（交付到对应 MES 实例热挂载，包内含 manifest.json）
#   standalone 独立应用（私有化整包，仅门户展示/售卖，不由平台或实例热挂载）
#   theme      主题模板包（装进 cms_templates，包内含 theme.json + Jinja2 文件）
DEV_METHODS = {"platform", "extension", "standalone", "theme"}


def _manifest_dict(value: Any) -> dict[str, Any]:
    """manifest_data 兼容 dict / JSON 字符串两种存储形态。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _stamp(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _ver_key(sub: store_models.AppSubmission) -> tuple:
    """发布行按版本号排序的 key；同版本号重复提交时用 id 兜底，取后提交的那条。"""
    return (ver_tuple(sub.version), sub.id or 0)


def _within(root: str, target: Path) -> bool:
    """判断 target 是否严格落在 root 之内（两者均须为 realpath 后的绝对路径）。

    不用 ``str(target).startswith(root)``：裸前缀比较会把 ``/x/uploads_evil``
    误判成 ``/x/uploads`` 的子路径。用 commonpath 按路径段比较。
    """
    try:
        common = os.path.commonpath([root, str(target)])
    except ValueError:
        return False
    return common == root and str(target) != root


# ============================================================
# manifest v2 发布校验（与实例侧 extension_host/manifest.py 同源）
# ============================================================

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")
TABLE_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
RETENTIONS = {"keep", "ask"}
TABLE_MODES = {"own", "read", "write"}

# 包内迁移一旦出现这些形态直接 400：实例侧重装会重跑迁移，破坏性 DDL 等于删客户数据
MIG_BLOCK_RES = [
    (re.compile(r"\bdrop\s+table\b", re.I), "DROP TABLE"),
    (re.compile(r"\btruncate\b", re.I), "TRUNCATE"),
    (re.compile(r"\brename\s+(?:table|column)\b", re.I), "RENAME"),
    (re.compile(r"\balter\s+table\b[^\"']*\bdrop\b", re.I), "ALTER ... DROP"),
    (re.compile(r"\balter\s+table\b[^\"']*\b(?:modify|change)\b", re.I), "ALTER 改列类型"),
]
ZIP_BLOCK_PARTS = {"__MACOSX", ".git", "node_modules", "__pycache__", ".state"}
ZIP_BLOCK_SUFFIX = (".bak", ".pyc", ".pyo", ".orig", ".rej", ".swp")


def _semver_ok(value: Any) -> bool:
    return bool(SEMVER_RE.match(str(value or "").strip()))


def manifest_is_v2(data: dict[str, Any]) -> bool:
    """v2 = 显式 manifest_version>=2、或声明了 schema_version（与宿主推断一致）。"""
    try:
        if int(data.get("manifest_version") or 0) >= 2:
            return True
    except (TypeError, ValueError):
        return True
    try:
        return int(data.get("schema_version") or 0) >= 1
    except (TypeError, ValueError):
        return True


def validate_manifest_v2(
    app_key: str, data: dict[str, Any], product: str, dev_method: str
) -> list[str]:
    """发布前把宿主会拒装的 v2 包挡在 400：写错了不该等到客户实例上才炸。"""
    errs: list[str] = []
    if not KEY_RE.match(app_key):
        errs.append(f"key 不符合 ^[a-z][a-z0-9_]{{1,63}}$：{app_key}")
    version = str(data.get("version") or "")
    if not _semver_ok(version):
        errs.append(f"version 不是 semver：{version!r}")
    min_core = data.get("min_core_version")
    if min_core is not None and not _semver_ok(min_core):
        errs.append(f"min_core_version 不是 semver：{min_core!r}")
    if data.get("max_core_version") is not None and not _semver_ok(data.get("max_core_version")):
        errs.append(f"max_core_version 不是 semver：{data.get('max_core_version')!r}")
    try:
        if int(data.get("schema_version") or 0) < 1:
            errs.append("schema_version 必须是 >=1 的整数")
    except (TypeError, ValueError):
        errs.append(f"schema_version 不是整数：{data.get('schema_version')!r}")
    if (data.get("product") or product) != product:
        errs.append(f"manifest.product（{data.get('product')}）与提交产品（{product}）不一致")
    if (data.get("dev_method") or dev_method) != dev_method:
        errs.append(f"manifest.dev_method（{data.get('dev_method')}）与提交方式（{dev_method}）不一致")

    perms = data.get("permissions") or []
    if not isinstance(perms, list):
        errs.append("permissions 必须是数组")
        perms = []
    seen: set[str] = set()
    for item in perms:
        code = str((item or {}).get("code") or "") if isinstance(item, dict) else ""
        if not code:
            errs.append(f"permission 缺 code：{item!r}")
            continue
        if not code.startswith(f"ext.{app_key}."):
            errs.append(f"权限码越界：{code} 必须以 ext.{app_key}. 开头")
        if code in seen:
            errs.append(f"权限码重复：{code}")
        seen.add(code)

    menus = data.get("menus") or []
    if not isinstance(menus, list):
        errs.append("menus 必须是数组")
        menus = []
    for m in menus:
        if not isinstance(m, dict):
            errs.append(f"menu 必须是对象：{m!r}")
            continue
        path = str(m.get("path") or "")
        slug = app_key.replace("_", "-")
        if not path.startswith("/ext/"):
            errs.append(f"菜单路径越界：{path!r} 必须以 /ext/ 开头")
        elif not path.startswith((f"/ext/{app_key}", f"/ext/{slug}")):
            errs.append(f"菜单路径越界：{path!r} 必须以 /ext/{app_key} 或 /ext/{slug} 开头")
        perm = m.get("permission")
        if perm and perm not in seen:
            errs.append(f"菜单权限 {perm} 未在 permissions 里声明")

    data_block = data.get("data") or {}
    if data_block and not isinstance(data_block, dict):
        errs.append("data 必须是对象")
        data_block = {}
    retention = str(data_block.get("retention") or "keep")
    if retention not in RETENTIONS:
        errs.append(f"data.retention 只允许 keep/ask（彻底清除永远由用户二次确认），得到 {retention!r}")
    tables = data_block.get("tables") or []
    if not isinstance(tables, list):
        errs.append("data.tables 必须是数组")
        tables = []
    own: set[str] = set()
    for t in tables:
        if not isinstance(t, dict):
            errs.append(f"data.tables 项必须是对象：{t!r}")
            continue
        name = str(t.get("name") or "")
        mode = str(t.get("mode") or "")
        if not TABLE_RE.match(name):
            errs.append(f"表名非法：{name!r}")
            continue
        if mode not in TABLE_MODES:
            errs.append(f"表 {name} 的 mode 只允许 own/read/write，得到 {mode!r}")
        if mode == "own":
            if not name.startswith("ext_"):
                errs.append(f"自有表 {name} 必须以 ext_ 开头（核心表不允许声明为 own）")
            if name in own:
                errs.append(f"自有表重复声明：{name}")
            own.add(name)

    deps = data.get("dependencies") or []
    if not isinstance(deps, list):
        errs.append("dependencies 必须是数组")
    else:
        for d in deps:
            if not isinstance(d, str) or not KEY_RE.match(d):
                errs.append(f"依赖项必须是扩展 key（小写+下划线）：{d!r}")

    tasks = data.get("tasks") or {}
    if tasks and not isinstance(tasks, dict):
        errs.append("tasks 必须是对象")
    return errs


def scan_package(names: list[str], reader) -> dict[str, Any]:
    """静态扫描包内迁移与脏文件，供审核页展示（不执行任何代码）。"""
    blocked: list[str] = []
    dirty: list[str] = []
    migrations: list[str] = []
    for name in names:
        parts = set(name.split("/"))
        if parts & ZIP_BLOCK_PARTS or name.endswith(ZIP_BLOCK_SUFFIX):
            dirty.append(name)
            continue
        low = name.lower()
        if low == "migrations.sql" or (low.endswith("/migrations.sql") and low.count("/") == 1):
            migrations.append(name)
            text = reader(name).decode("utf-8", errors="replace")
            for rx, label in MIG_BLOCK_RES:
                if rx.search(text):
                    blocked.append(f"{name}: {label}")
        elif low.endswith(".py") and (
            low.startswith("migrations/") or "/migrations/" in low
        ):
            migrations.append(name)
            text = reader(name).decode("utf-8", errors="replace")
            for rx, label in MIG_BLOCK_RES:
                if rx.search(text):
                    blocked.append(f"{name}: {label}")
            if "def apply(" not in text:
                blocked.append(f"{name}: 迁移文件缺少 apply(db, ctx)")
    return {
        "migrations": sorted(migrations),
        "blocked": sorted(set(blocked)),
        "dirty_files": sorted(dirty)[:50],
        "ok": not blocked and not dirty,
    }


def _require_any(*codes: str):
    """任一权限码通过即可（用于兼容旧码 store:review 与新码 app.store.*）。"""
    from cenkor_admin.api.deps import user_has_permission

    async def checker(user: auth_models.User = Depends(get_current_user)) -> auth_models.User:
        if not any(user_has_permission(user, c) for c in codes):
            raise HTTPException(403, f"无权限：需要 {list(codes)} 之一")
        return user

    return checker


async def _installed_map(db: AsyncSession) -> dict[str, str]:
    """平台已安装应用：{app_key: version}"""
    rows = (
        await db.execute(
            select(InstalledApp.key, InstalledApp.version).where(InstalledApp.status == "installed")
        )
    ).all()
    return dict(rows)


async def _installed_theme_map(db: AsyncSession, site_id: int) -> dict[str, str]:
    """该站点已安装主题：{theme: version}（版本取自 cms_templates 中的 theme.json）

    主题是**按站点**装的：A 站装了某主题不代表 B 站装了，所以必须带 site_id 过滤。
    """
    from cenkor_admin.apps.cms import models as cms_models

    rows = (
        await db.execute(
            select(cms_models.CmsTemplate.theme, cms_models.CmsTemplate.content)
            .where(
                cms_models.CmsTemplate.path == "theme.json",
                cms_models.CmsTemplate.site_id == site_id,
            )
        )
    ).all()
    installed: dict[str, str] = {}
    for theme, content in rows:
        try:
            data = json.loads(content) if content else {}
        except (TypeError, ValueError):
            continue
        version = str(data.get("version") or "")
        if not version:
            continue
        current = installed.get(theme)
        if current is None or ver_tuple(version) > ver_tuple(current):
            installed[theme] = version
    return installed


async def _get_intro(db: AsyncSession, product: str, app_key: str):
    """按 (product, app_key) 取应用富介绍旁表记录（可能为 None）。"""
    return (await db.execute(
        select(store_models.AppIntro).where(
            store_models.AppIntro.product == product,
            store_models.AppIntro.app_key == app_key,
        )
    )).scalar_one_or_none()


async def _intros_map(db: AsyncSession, keys):
    """批量取富介绍：{(product, app_key): AppIntro}。按 app_key 一次捞回再本地配对。"""
    app_keys = {k[1] for k in keys}
    if not app_keys:
        return {}
    rows = (await db.execute(
        select(store_models.AppIntro).where(store_models.AppIntro.app_key.in_(app_keys))
    )).scalars().all()
    return {(r.product, r.app_key): r for r in rows}


@router.get("/apps", response_model=dict[str, Any])
async def public_store_apps(
    db: AsyncSession = Depends(get_db),
    q: str | None = Query(None, description="关键词：名称 / 描述 / 作者 / 标签 / 标识"),
    category: str | None = Query(None, description="分类过滤"),
    product: str | None = Query(None, description="目标产品/宿主过滤：cenkormes / lightmes / cenkor-admin ...；留空=全部"),
    sort: str = Query("updated", pattern="^(updated|downloads|name)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(12, ge=1, le=100),
):
    """应用商店公开目录：每个 app_key 只取最新的 approved/installed 版本。

    支持关键词搜索、分类筛选、排序与分页；facets 供前端渲染分类计数。
    """
    stmt = (
        select(store_models.AppSubmission, store_models.Developer.display_name)
        .join(store_models.Developer, store_models.AppSubmission.developer_id == store_models.Developer.id)
        .where(store_models.AppSubmission.status.in_(["approved", "published", "installed"]))
        .where(store_models.AppSubmission.yanked_at.is_(None))
        # 上架才是对外可见的开关：审核通过(approved)但未上架(published_at 为空)不进目录。
        # 已安装行永远可见（老客户要能看到自己装着什么），撤回上架(yanked)则直接隐藏。
        .where(
            (store_models.AppSubmission.published_at.is_not(None))
            | (store_models.AppSubmission.status == "installed")
        )
        .where(store_models.Developer.status == "active")
    )
    if product:
        stmt = stmt.where(store_models.AppSubmission.product == product)
    rows = (await db.execute(stmt)).all()

    # 每个 app_key 对外只留一行：取「版本号最大」的那条，不是 id 最大的那条。
    # 按 id 选会踩坑——开发者先上 2.0、再补一版 1.9 修现场问题，目录就长期停在旧版本号上，
    # 而 has_update 又据此催用户去「升级」到一个更旧的包。
    grouped: dict[str, list] = {}
    for r in rows:
        grouped.setdefault(r[0].app_key, []).append(r)
    picks = [max(g, key=lambda r: _ver_key(r[0])) for g in grouped.values()]

    installed = await _installed_map(db)
    installed_themes = await _installed_theme_map(db, current_site_id() or 1)
    # 批量取价格视图（跨源码边界桥）：未装 commerce 时为空 dict ——
    # 商店照常返回，只是不带价格，接口不会因缺定价模块而失败。
    prices = await pricing_bridge.price_map(db, [s.app_key for s, _ in picks])

    intros = await _intros_map(db, [(s.product, s.app_key) for s, _ in picks])
    all_items: list[dict[str, Any]] = []
    for s, author in picks:
        manifest = _manifest_dict(s.manifest_data)
        showcase = SHOWCASE.get(s.app_key, {})
        intro = intros.get((s.product, s.app_key))
        # 主题装在 cms_templates，应用装在 platform_apps，两套已装状态分开取
        installed_version = (
            installed_themes.get(s.app_key)
            if (s.dev_method or "") == "theme"
            else installed.get(s.app_key)
        )
        versions = [
            {
                "version": r[0].version,
                "status": r[0].status,
                "published_at": _stamp(r[0].published_at),
                "changelog": r[0].changelog,
                "schema_version": r[0].schema_version,
                "min_core_version": r[0].min_core_version,
                "yanked": r[0].is_yanked,
            }
            for r in sorted(grouped.get(s.app_key, []), key=lambda x: _ver_key(x[0]), reverse=True)
        ]
        all_items.append({
            "id": s.id,
            "key": s.app_key,
            "app_key": s.app_key,
            "product": s.product,
            "dev_method": s.dev_method or ("platform" if (s.product or "cenkor-admin") == "cenkor-admin" else "extension"),
            "name": s.name,
            "version": s.version,
            # 目录每个 app_key 只剩一行，version 即对外声明的最新版本；
            # 单列一个 latest_version 是给实例侧（老 hub 无此字段则退回 version）的显式口径。
            "latest_version": s.version,
            "description": s.description or "",
            "summary": (intro.summary if intro else None) or manifest.get("summary") or showcase.get("summary") or (s.description or ""),
            "icon": s.icon,
            "category": s.category,
            "category_label": CATEGORY_LABELS.get(s.category, s.category),
            "author": author,
            "tags": (intro.tags if intro and intro.tags else None) or manifest.get("tags") or showcase.get("tags") or [],
            "download_count": s.download_count,
            "installed": installed_version is not None,
            "installed_version": installed_version,
            "has_update": bool(installed_version and ver_gt(s.version, installed_version)),
            "updated_at": _stamp(s.updated_at),
            # None = 免费 / 未定价（前端据此展示「免费」）
            # manifest v2 契约：实例侧按 min_core_version 判「能不能装」，
            # 按 schema_version 判「要不要跑升级迁移」；changelog 供更新弹窗展示。
            "schema_version": s.schema_version,
            "min_core_version": s.min_core_version,
            "changelog": s.changelog,
            "published_at": _stamp(s.published_at),
            "versions": versions,
            "price": prices.get(s.app_key),
        })

    items = all_items
    keyword = (q or "").strip().lower()
    if keyword:
        def _hit(it: dict[str, Any]) -> bool:
            haystack = " ".join([
                str(it["name"]), str(it["key"]), str(it["description"]),
                str(it["author"]), " ".join(it["tags"]),
            ]).lower()
            return keyword in haystack

        items = [it for it in items if _hit(it)]

    facets_source = items
    if category:
        items = [it for it in items if it["category"] == category]

    if sort == "downloads":
        items = sorted(items, key=lambda it: (-it["download_count"], it["name"]))
    elif sort == "name":
        items = sorted(items, key=lambda it: it["name"])
    else:
        items = sorted(items, key=lambda it: it["updated_at"] or "", reverse=True)

    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start:start + page_size]

    counts: dict[str, int] = {}
    for it in facets_source:
        counts[it["category"]] = counts.get(it["category"], 0) + 1
    ordered = [c for c in CATEGORY_ORDER if c in counts] + [c for c in counts if c not in CATEGORY_ORDER]

    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + len(page_items) < total,
        "facets": [
            {"key": c, "label": CATEGORY_LABELS.get(c, c), "count": counts[c]}
            for c in ordered
        ],
        "stats": {
            "apps": len(all_items),
            "installed": sum(1 for it in all_items if it["installed"]),
            "upgradable": sum(1 for it in all_items if it["has_update"]),
            "downloads": sum(it["download_count"] for it in all_items),
        },
    }


@router.get("/apps/{app_key}", response_model=dict[str, Any])
async def public_store_app_detail(
    app_key: str,
    db: AsyncSession = Depends(get_db),
):
    """应用详情：最新版本 + 版本历史 + 权限清单 + 平台安装状态。"""
    stmt = (
        select(store_models.AppSubmission, store_models.Developer)
        .join(store_models.Developer, store_models.AppSubmission.developer_id == store_models.Developer.id)
        .where(store_models.AppSubmission.app_key == app_key)
        .where(store_models.AppSubmission.status.in_(["approved", "published", "installed"]))
        .where(store_models.AppSubmission.yanked_at.is_(None))
        .where(
            (store_models.AppSubmission.published_at.is_not(None))
            | (store_models.AppSubmission.status == "installed")
        )
        .where(store_models.Developer.status == "active")
        .order_by(store_models.AppSubmission.id.desc())
    )
    rows = (await db.execute(stmt)).all()
    if not rows:
        raise HTTPException(404, "应用不存在或尚未上架")

    # 详情页同样按版本号取最新，与目录口径一致；SQL 里的 id 排序只是给并列版本兜底。
    ordered = sorted(rows, key=lambda r: _ver_key(r[0]), reverse=True)
    latest, dev = ordered[0]
    manifest = _manifest_dict(latest.manifest_data)
    showcase = SHOWCASE.get(app_key, {})
    intro = await _get_intro(db, latest.product, app_key)
    inst = await db.get(InstalledApp, app_key)
    installed_version = inst.version if inst and inst.status == "installed" else None
    # 价格视图（跨源码边界桥）：未装 commerce 时为 {}
    prices = await pricing_bridge.price_map(db, [app_key])

    history = [
        {
            "version": s.version,
            "status": s.status,
            "released_at": _stamp(s.published_at or s.reviewed_at or s.created_at),
            "download_count": s.download_count,
            "changelog": s.changelog,
            "schema_version": s.schema_version,
            "min_core_version": s.min_core_version,
            "is_current": s.id == latest.id,
        }
        for s, _dev in ordered
    ]
    # 平台已安装但已不在上架记录里的版本，同样作为历史项展示
    if installed_version and not any(h["version"] == installed_version for h in history):
        history.append({
            "version": installed_version,
            "status": "installed",
            "released_at": None,
            "download_count": 0,
            "is_current": False,
        })

    permissions = manifest.get("permissions_required") or []
    menus = manifest.get("menus") or []

    return {
        "id": latest.id,
        "key": app_key,
        "app_key": app_key,
        "dev_method": latest.dev_method or ("platform" if (latest.product or "cenkor-admin") == "cenkor-admin" else "extension"),
        "name": latest.name,
        "version": latest.version,
        "latest_version": latest.version,
        "description": latest.description or "",
        "summary": (intro.summary if intro else None) or manifest.get("summary") or showcase.get("summary") or (latest.description or ""),
        "highlights": (intro.highlights if intro and intro.highlights else None) or manifest.get("highlights") or showcase.get("highlights") or [],
        "tags": (intro.tags if intro and intro.tags else None) or manifest.get("tags") or showcase.get("tags") or [],
        "screenshots": (intro.screenshots if intro and intro.screenshots else None) or manifest.get("screenshots") or showcase.get("screenshots") or [],
        "long_description": (intro.long_description if intro else None),
        "icon": latest.icon,
        "category": latest.category,
        "category_label": CATEGORY_LABELS.get(latest.category, latest.category),
        "download_count": latest.download_count,
        "updated_at": _stamp(latest.updated_at),
        "released_at": _stamp(latest.reviewed_at or latest.created_at),
        "developer": {
            "name": dev.display_name,
            "website": dev.website,
            "description": dev.description,
        },
        "installed": installed_version is not None,
        "installed_version": installed_version,
        "has_update": bool(installed_version and ver_gt(latest.version, installed_version)),
        "has_frontend": bool(inst.has_frontend) if inst else False,
        # None = 免费 / 未定价
        "price": prices.get(app_key),
        "permissions": permissions,
        "permission_count": len(permissions),
        "menu_count": len(menus),
        "min_platform_version": manifest.get("min_platform_version"),
        "min_core_version": latest.min_core_version or manifest.get("min_core_version"),
        "schema_version": latest.schema_version or manifest.get("schema_version"),
        "changelog": latest.changelog or manifest.get("changelog"),
        "dependencies": manifest.get("dependencies") or [],
        "versions": history,
        "install_hint": "管理员可在「系统 → 应用管理」中安装或升级该应用",
    }


# ============================================================
# 应用提交
# ============================================================

@router.get("/submissions", response_model=dict[str, Any])
async def list_submissions(
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
    status: str | None = None,
    developer_id: int | None = None,
    only_active: bool = Query(False, description="仅返回每个 app_key 当前活跃的那条（installed/approved 各自最新一条）"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """查看应用提交列表。管理员看全部，普通开发者只看自己的。"""
    # only_active：每个 app_key 在指定 status 下，只保留最新一条；
    #              且 platform_apps.status 必须为 installed（避免出现"已卸载却还在已安装列表"）。
    if only_active:
        from sqlalchemy import func as sa_func

        from cenkor_admin.apps.system.models import InstalledApp as _IA
        # 1) 找出当前 platform_apps 里 status=installed 的 app_key 集合
        active_keys_rows = (await db.execute(
            select(_IA.key).where(_IA.status == "installed")
        )).scalars().all()
        active_keys = set(active_keys_rows)

        # 2) 找出每个 app_key 的最新（按 id 最大）submission
        inner = (
            select(
                store_models.AppSubmission.app_key,
                sa_func.max(store_models.AppSubmission.id).label("max_id"),
            )
            .group_by(store_models.AppSubmission.app_key)
        )
        if status:
            inner = inner.where(store_models.AppSubmission.status == status)
        if developer_id is not None:
            inner = inner.where(store_models.AppSubmission.developer_id == developer_id)
        inner = inner.subquery()
        active_ids_subq = select(inner.c.max_id)
        all_ids = (await db.execute(active_ids_subq)).scalars().all()

        # 3) 过滤：只保留 app_key 仍处于 installed 状态的
        # 需要再次查询拿到 app_key 然后过滤
        rows_with_key = (await db.execute(
            select(store_models.AppSubmission.id, store_models.AppSubmission.app_key)
            .where(store_models.AppSubmission.id.in_(all_ids))
        )).all()
        only_active_ids = {r[0] for r in rows_with_key if r[1] in active_keys}
    else:
        only_active_ids = None
    stmt = (
        select(store_models.AppSubmission, store_models.Developer.display_name)
        .join(store_models.Developer, store_models.AppSubmission.developer_id == store_models.Developer.id)
        .order_by(store_models.AppSubmission.created_at.desc())
    )

    # 如果是 portal 用户，自动限制只看自己的提交
    if auth["user_type"] == "portal":
        dev = (await db.execute(
            select(store_models.Developer).where(
                store_models.Developer.user_id == auth["user_id"]
            )
        )).scalar_one_or_none()
        if not dev:
            developer_id = -1  # 无开发者身份，返回空
        else:
            developer_id = dev.id

    if status:
        stmt = stmt.where(store_models.AppSubmission.status == status)
    if developer_id is not None:
        stmt = stmt.where(store_models.AppSubmission.developer_id == developer_id)
    if only_active_ids is not None:
        if not only_active_ids:
            return {"items": [], "total": 0}
        stmt = stmt.where(store_models.AppSubmission.id.in_(only_active_ids))

    # 注意：不可用 stmt.whereclause 拼 count —— 无筛选条件时 whereclause 为 None，
    # 会生成 `WHERE NULL` 导致 total 恒为 0。直接用 stmt 的 subquery（同 list_developers）。
    count = (await db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    )).scalar() or 0
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = (await db.execute(stmt)).all()

    return {
        "items": [
            {"id": s.id, "app_key": s.app_key, "name": s.name, "version": s.version,
             "description": s.description, "icon": s.icon, "category": s.category,
             "status": s.status, "review_note": s.review_note, "product": s.product or "cenkor-admin",
             "dev_method": s.dev_method or ("platform" if (s.product or "cenkor-admin") == "cenkor-admin" else "extension"),
             "author": author,
             "download_count": s.download_count,
             # 上架/撤回与 manifest v2 契约：审核页与开发者中心据此展示状态与兼容性
             "schema_version": s.schema_version,
             "min_core_version": s.min_core_version,
             "changelog": s.changelog,
             "published_at": _stamp(s.published_at),
             "yanked_at": _stamp(s.yanked_at),
             "is_published": s.is_published,
             "file_hash": s.file_hash,
             "created_at": s.created_at.isoformat() if s.created_at else None,
             "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else None}
            for s, author in rows
        ],
        "total": count,
    }


@router.post("/submissions/precheck")
async def precheck_package(
    file: UploadFile = File(...),
    app_key: str = Form(""),
    product: str = Form("cenkor-admin"),
    dev_method: str = Form("extension"),
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """上传前体检：manifest 摘要 + 迁移静态扫描 + 包 SHA256。

    与 submit_app 用同一套校验函数，所以「这里绿了、提交被 400」不会发生；
    开发者不必先提交一次再回来读报错。
    """
    if not file.filename or not file.filename.endswith(".zip"):
        raise HTTPException(400, "请上传 ZIP 文件")
    content = await file.read(MAX_APP_UPLOAD_BYTES + 1)
    if len(content) > MAX_APP_UPLOAD_BYTES:
        raise HTTPException(413, "应用包过大")
    sha256 = hashlib.sha256(content).hexdigest()

    # theme 包走 theme_package.validate_package，与后台导入 / 商店安装同一口径
    if dev_method == "theme":
        from cenkor_admin.apps.cms import theme_install as _ti
        from cenkor_admin.apps.cms import theme_package as _tp

        try:
            raw_files, too_big = _ti.unzip_theme_package(content)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        check = _tp.validate_package(raw_files, expected_key=app_key or None, require_manifest=True)
        errors = [e["message"] for e in (too_big + check.errors)]
        manifest = check.manifest
        return {
            "ok": not errors,
            "errors": errors,
            "app_key": manifest.key if manifest else None,
            "name": manifest.name if manifest else None,
            "version": manifest.version if manifest else None,
            "dev_method": "theme",
            "sha256": sha256,
            "size": len(content),
            "theme": {
                "settings_count": len(manifest.settings) if manifest else 0,
                "widgets_count": len(manifest.widgets) if manifest else 0,
                "asset_kinds": list(manifest.asset_kinds) if manifest else [],
                "has_js": "js" in manifest.asset_kinds if manifest else False,
                "files": sorted(check.files.keys()),
            },
            "warnings": check.warnings,
        }

    # 以下为 extension / platform / standalone 包的体检
    try:
        with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
            names = zf.namelist()
            if dev_method == "platform":
                # 平台内置应用（platform）：manifest.py + __init__.py，与 submit_app 同一口径。
                # 闭源商业应用（如 mall）走这条；包内闭源迁移放 alembic/versions/closed/。
                if "manifest.py" not in names:
                    raise HTTPException(400, "平台应用包缺少 manifest.py")
                if "__init__.py" not in names:
                    raise HTTPException(400, "平台应用包缺少 __init__.py")
                try:
                    manifest = _parse_manifest(zf.read("manifest.py").decode("utf-8"))
                except UnicodeDecodeError:
                    manifest = None
                if not manifest:
                    raise HTTPException(400, "manifest.py 解析失败")
                for rn in (n for n in names if n.endswith("router.py")):
                    rc = zf.read(rn).decode("utf-8", errors="ignore")
                    if "from apps." in rc or "import apps." in rc:
                        raise HTTPException(
                            400,
                            "router.py 中使用了错误的 import 路径 `apps.*`，"
                            f"请改为 `from cenkor_admin.apps.{app_key or 'xxx'} import models` 或 `from . import models`",
                        )
                scan = scan_package(names, zf.read)
            else:
                manifest_name = next(
                    (n for n in names
                     if n == "manifest.json" or (n.endswith("/manifest.json") and n.count("/") == 1)),
                    None,
                )
                if not manifest_name:
                    raise HTTPException(400, "扩展包缺少 manifest.json")
                try:
                    manifest = json.loads(zf.read(manifest_name).decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise HTTPException(400, "manifest.json 解析失败") from None
                if not isinstance(manifest, dict):
                    raise HTTPException(400, "manifest.json 结构非法")
                scan = scan_package(names, zf.read)
    except zipfile.BadZipFile:
        raise HTTPException(400, "ZIP 文件损坏") from None

    key = (app_key or str(manifest.get("key") or "")).strip()
    errors: list[str] = []
    if key and manifest.get("key") != key:
        errors.append(f"manifest.key（{manifest.get('key')}）与表单 app_key（{key}）不一致")
    v2 = manifest_is_v2(manifest)
    if v2:
        errors += validate_manifest_v2(key or str(manifest.get("key") or ""), manifest, product, dev_method)
    if not scan["ok"]:
        errors += scan["blocked"] + scan["dirty_files"][:5]

    perms = [p for p in (manifest.get("permissions") or []) if isinstance(p, dict)]
    data = manifest.get("data") or {}
    return {
        "ok": not errors,
        "errors": errors,
        "app_key": manifest.get("key"),
        "name": manifest.get("name"),
        "version": manifest.get("version"),
        "manifest_version": 2 if v2 else 1,
        "schema_version": manifest.get("schema_version"),
        "min_core_version": manifest.get("min_core_version"),
        "product": manifest.get("product") or product,
        "dev_method": manifest.get("dev_method") or dev_method,
        "sha256": sha256,
        "size": len(content),
        "permissions": perms,
        "menus": manifest.get("menus") or [],
        "data_policy": {
            "retention": data.get("retention") or "keep",
            "own_tables": [t.get("name") for t in (data.get("tables") or [])
                           if isinstance(t, dict) and t.get("mode") == "own"],
            "read_tables": [t.get("name") for t in (data.get("tables") or [])
                            if isinstance(t, dict) and t.get("mode") == "read"],
            "files": data.get("files") or [],
        },
        "tasks": manifest.get("tasks") or {},
        "dependencies": manifest.get("dependencies") or [],
        "scan": scan,
    }


@router.post("/submissions", status_code=201)
async def submit_app(
    file: UploadFile = File(...),
    app_key: str = Form(...),
    name: str = Form(...),
    version: str = Form(...),
    description: str = Form(""),
    category: str = Form("system"),
    product: str = Form("cenkor-admin"),
    dev_method: str = Form("extension"),
    pricing: str = Form(""),
    changelog: str = Form("", description="本版更新日志，门户详情与实例更新弹窗展示"),
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """开发者上传应用 ZIP 包（可选同时提交定价：原价 / 售价 / 限时促销）"""
    # 提交者必须是门户账号：Developer.user_id 指向 portal_users.id，
    # admin token 的 user_id 是后台 users 表的主键——两个身份空间互不相干，
    # 若放行会拿 admin id 去撞 portal_users，恰好命中同号开发者造成归属错乱。
    if auth["user_type"] != "portal":
        raise HTTPException(403, "请使用开发者门户账号提交应用（管理后台请走「应用市场」模块）")
    user_id = auth["user_id"]

    # 检查开发者身份
    dev = (await db.execute(
        select(store_models.Developer).where(store_models.Developer.user_id == user_id)
    )).scalar_one_or_none()
    if not dev:
        raise HTTPException(403, "请先注册为开发者")

    # 校验文件
    if not file.filename or not file.filename.endswith(".zip"):
        raise HTTPException(400, "请上传 ZIP 文件")

    # 校验 app_key 格式
    import re
    if not re.fullmatch(r"[a-z][a-z0-9\-_]{1,49}", app_key):
        raise HTTPException(400, "app_key 格式错误：小写字母开头，只含小写字母/数字/下划线/连字符，2-50位")

    # 校验 version 格式（参与落盘文件名，必须防 ../ 等路径穿越）
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\.\-_]{0,19}", version):
        raise HTTPException(400, "version 格式错误：字母/数字开头，仅含字母数字与 . - _，最长 20 位")

    # 归一化并校验 product / dev_method（模块级白名单，避免各处硬编码漂移）
    product = (product or "cenkor-admin").strip() or "cenkor-admin"
    dev_method = (dev_method or "").strip()
    if product not in ALLOWED_PRODUCTS:
        raise HTTPException(400, f"未知产品「{product}」，允许值：{sorted(ALLOWED_PRODUCTS)}")
    if dev_method not in DEV_METHODS:
        raise HTTPException(400, f"未知开发方式「{dev_method}」，允许值：{sorted(DEV_METHODS)}")

    # ---- 查重与版本闸门：必须在落盘之前 ----
    # 落盘是 `UPLOAD_DIR/{app_key}-{version}.zip` 直接覆盖写。若先写盘再判重，
    # 同版本重传会先把磁盘包换掉、再抛 409 退出，而这条 (product, app_key, version)
    # 下已 approved 的老行 file_path 正指向这个文件、file_hash 还是旧的 —— 包内容
    # 与指纹就此失真。这两道校验只依赖 Form 参数与库里的行，不碰包体，所以能前置。
    existing = (await db.execute(
        select(store_models.AppSubmission).where(
            store_models.AppSubmission.product == product,
            store_models.AppSubmission.app_key == app_key,
            store_models.AppSubmission.version == version,
        )
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(409, f"版本 {version} 已存在")

    from packaging.version import InvalidVersion as _InvalidVersion
    from packaging.version import Version as _Version

    from cenkor_admin.apps.system.models import InstalledApp as _InstalledApp
    try:
        new_v = _Version(version)
    except _InvalidVersion:
        raise HTTPException(400, f"version 格式非法，应为 semver（如 1.0.0）：{version}")
    installed_row = (await db.execute(
        select(_InstalledApp).where(_InstalledApp.key == app_key)
    )).scalar_one_or_none()
    if installed_row and installed_row.status == "installed":
        try:
            current_v = _Version(installed_row.version)
            if new_v <= current_v:
                raise HTTPException(
                    400,
                    f"新版本 {version} 必须严格大于已安装版本 {installed_row.version}",
                )
        except _InvalidVersion:
            pass  # 已安装版本号解析失败时不阻塞新版本

    # 定价（可选）：提交时即可带价，JSON 字符串。规则由公开的 pricing_rules 统一校验，
    # 在落盘之前就拦掉非法组合，避免白传一个几百 MB 的包。
    price_payload: dict[str, Any] | None = None
    if (pricing or "").strip():
        try:
            _parsed = json.loads(pricing)
        except json.JSONDecodeError:
            raise HTTPException(400, "定价参数不是合法 JSON") from None
        try:
            price_payload = pricing_rules.normalize_price_fields(_parsed)
        except pricing_rules.PriceRuleError as exc:
            raise HTTPException(400, f"定价不合法：{exc}") from None

    # 读包 → 内存校验 → 校验通过才落盘。落盘早于校验时，失败路径只能靠 finally 删盘
    # 补救，而 key 不符这类失败包体本身是合法 zip，判据稍不留神就会漏删孤包。
    content = await file.read(MAX_APP_UPLOAD_BYTES + 1)
    if len(content) > MAX_APP_UPLOAD_BYTES:
        raise HTTPException(413, f"应用包过大（超过 {MAX_APP_UPLOAD_BYTES // 1024 // 1024}MB 上限）")

    file_hash = hashlib.sha256(content).hexdigest()

    # 解压校验 manifest：按 dev_method（交付安装目标）分支
    # - platform   平台内置应用：manifest.py + __init__.py（装进 cenkor-admin 自身）
    # - extension  产品扩展插件：manifest.json（交付到对应 MES 实例热挂载）
    # - standalone 独立应用：私有化整包，仅门户展示/售卖，不做安装向强校验
    # - theme      主题模板包：theme.json + Jinja2 文件（装进 cms_templates）
    manifest_data = None
    pkg_scan: dict[str, Any] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
            names = zf.namelist()
            if dev_method == "extension":
                # 产品扩展包：根目录或单层目录下要有 manifest.json
                manifest_name = next(
                    (
                        n for n in names
                        if n == "manifest.json" or (n.endswith("/manifest.json") and n.count("/") == 1)
                    ),
                    None,
                )
                if not manifest_name:
                    raise HTTPException(400, "扩展包缺少 manifest.json")
                try:
                    manifest_data = json.loads(zf.read(manifest_name).decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise HTTPException(400, "manifest.json 解析失败") from None
                if not isinstance(manifest_data, dict):
                    raise HTTPException(400, "manifest.json 结构非法（应为对象）")
                if manifest_data.get("key") != app_key:
                    raise HTTPException(400, f"manifest.json 中的 key ({manifest_data.get('key')}) 与提交的 app_key ({app_key}) 不一致")
                if not manifest_data.get("version"):
                    raise HTTPException(400, "manifest.json 缺少 version")
                # 一致性：扩展包 manifest 若声明 product，须与提交产品一致
                _mp = manifest_data.get("product")
                if _mp and _mp != product:
                    raise HTTPException(400, f"manifest.product（{_mp}）与提交产品（{product}）不一致")
                # manifest v2：宿主会拒装的字段必须在发布前 400（存量 v1 包继续放行）
                if manifest_is_v2(manifest_data):
                    _errs = validate_manifest_v2(app_key, manifest_data, product, dev_method)
                    if _errs:
                        raise HTTPException(400, "manifest v2 校验不通过：" + "；".join(_errs[:8]))
                # 静态扫描迁移与脏文件：破坏性 DDL 进包等于在客户库上删数据
                pkg_scan = scan_package(names, zf.read)
                if not pkg_scan["ok"]:
                    bad = (pkg_scan["blocked"] + pkg_scan["dirty_files"])[:8]
                    raise HTTPException(400, "包内存在被禁止的文件或破坏性迁移：" + "；".join(bad))
                manifest_data["_scan"] = pkg_scan
            elif dev_method == "platform":
                # 平台内置应用：manifest.py + __init__.py（模块式，装进平台自身）
                if "manifest.py" not in names:
                    raise HTTPException(400, "平台应用包缺少 manifest.py")
                if "__init__.py" not in names:
                    raise HTTPException(400, "平台应用包缺少 __init__.py")

                # 读取并解析 manifest
                manifest_content = zf.read("manifest.py").decode("utf-8")
                manifest_data = _parse_manifest(manifest_content)
                if not manifest_data:
                    raise HTTPException(400, "manifest.py 解析失败")

                # 校验 key 一致性
                if manifest_data.get("key") != app_key:
                    raise HTTPException(400, f"manifest 中的 key ({manifest_data.get('key')}) 与提交的 app_key ({app_key}) 不一致")

                # 校验 router.py import 路径（常见错误：from apps.xxx）
                router_names = [n for n in names if n.endswith("router.py")]
                for rn in router_names:
                    router_content = zf.read(rn).decode("utf-8", errors="ignore")
                    if "from apps." in router_content or "import apps." in router_content:
                        raise HTTPException(
                            400,
                            "router.py 中使用了错误的 import 路径 `apps.*`，"
                            f"请改为 `from cenkor_admin.apps.{app_key} import models` 或 `from . import models`",
                        )
            elif dev_method == "theme":
                # 主题模板包：theme.json + Jinja2 文件，装进 cms_templates
                from cenkor_admin.apps.cms import theme_install as _ti
                from cenkor_admin.apps.cms import theme_package as _tp

                try:
                    raw_files, too_big = _ti.unzip_theme_package(content)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc

                check = _tp.validate_package(raw_files, expected_key=app_key, require_manifest=True)
                errors = too_big + check.errors
                if errors:
                    raise HTTPException(
                        400,
                        {"message": f"{len(errors)} 个文件未通过校验，已整体拒绝",
                         "errors": errors, "warnings": check.warnings},
                    )

                manifest = check.manifest
                if manifest is None:
                    raise HTTPException(400, "主题包解析失败：缺少 theme.json")

                # key 一致性：清单 key 必须与提交的 app_key 相同
                if manifest.key != app_key:
                    raise HTTPException(400, f"theme.json 中的 key ({manifest.key}) 与提交的 app_key ({app_key}) 不一致")

                # 版本一致性：清单 version 必须与提交的 version 相同
                if manifest.version != version:
                    raise HTTPException(400, f"theme.json 中的 version ({manifest.version}) 与提交的 version ({version}) 不一致")

                # 把主题元数据存进 manifest_data，供审核与安装使用
                manifest_data = manifest.as_dict()
                manifest_data["_theme"] = {
                    "key": manifest.key,
                    "settings_count": len(manifest.settings),
                    "widgets_count": len(manifest.widgets),
                    "asset_kinds": list(manifest.asset_kinds),
                    "has_js": "js" in manifest.asset_kinds,
                    "files": sorted(check.files.keys()),
                }
            else:
                # 独立应用（standalone）：私有化整包，仅门户展示/售卖，不做安装向强校验。
                # 宽松要求：包内含 manifest.json 或 README 即可；有 manifest.json 则解析留档。
                _has_readme = any(
                    n.upper().startswith("README") or n.upper().endswith("/README.MD")
                    for n in names
                )
                _mn = next(
                    (
                        n for n in names
                        if n == "manifest.json" or (n.endswith("/manifest.json") and n.count("/") == 1)
                    ),
                    None,
                )
                if not _mn and not _has_readme:
                    raise HTTPException(400, "独立应用包需包含 manifest.json 或 README")
                if _mn:
                    try:
                        _md = json.loads(zf.read(_mn).decode("utf-8"))
                        if isinstance(_md, dict):
                            manifest_data = _md
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        pass
                if not manifest_data:
                    # 仅有 README：留最小占位，避免 standalone 包被后面的建单流程判成空 manifest
                    manifest_data = {"key": app_key, "name": name or app_key, "_standalone": True}
    except zipfile.BadZipFile:
        raise HTTPException(400, "ZIP 文件损坏") from None

    # 包体校验全部通过，此刻才允许占住 UPLOAD_DIR/{product}/{app_key}/{version}/
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # 路径注入防御（CodeQL py/path-injection）：上面的正则白名单不被 CodeQL 认作 barrier，
    # 补 realpath 包含性校验，下游统一使用净化后的 zip_dir / zip_path。
    upload_root = os.path.realpath(UPLOAD_DIR)
    zip_dir = Path(os.path.realpath(os.path.join(upload_root, product, app_key, version)))
    if not _within(upload_root, zip_dir):
        raise HTTPException(400, "提交路径越出上传目录")
    zip_path = Path(os.path.realpath(os.path.join(str(zip_dir), f"{file_hash}.zip")))
    if not _within(upload_root, zip_path):
        raise HTTPException(400, "提交路径越出上传目录")
    if zip_path.exists():
        if hashlib.sha256(zip_path.read_bytes()).hexdigest() != file_hash:
            raise HTTPException(409, "同版本已存在不同内容的包，拒绝覆盖")
    else:
        zip_dir.mkdir(parents=True, exist_ok=True)
        if any(zip_dir.glob("*.zip")):
            raise HTTPException(409, f"{product}/{app_key}/{version} 已有另一份包体，同一版本只允许一份内容")
        zip_path.write_bytes(content)

    try:
        _schema_version = int(manifest_data.get("schema_version") or 0) or None
    except (TypeError, ValueError):
        _schema_version = None
    _min_core_version = str(manifest_data.get("min_core_version") or "").strip() or None
    _changelog = (
        (changelog or "").strip()
        or str(manifest_data.get("changelog") or "").strip()
        or None
    )

    submission = store_models.AppSubmission(
        developer_id=dev.id,
        product=product,
        dev_method=dev_method,
        app_key=app_key,
        name=name or manifest_data.get("name", app_key),
        version=version,
        description=description or manifest_data.get("description", ""),
        icon=manifest_data.get("icon", "📦"),
        category=category,
        manifest_data=manifest_data,
        file_path=str(zip_path),
        file_hash=file_hash,
        schema_version=_schema_version,
        min_core_version=_min_core_version,
        changelog=_changelog,
        status="pending",
    )
    db.add(submission)
    await db.commit()
    await db.refresh(submission)

    # 提交时带的价格：派发事件让收费应用（commerce）落库。
    # 底座部署没装该应用时 events 返回空，定价不落库但提交照常成功。
    pricing_saved = False
    if price_payload is not None:
        try:
            results = await hooks.dispatch(
                "app.submitted",
                app_key=app_key,
                developer_id=dev.id,
                submission_id=submission.id,
                # 定价行的定位键是 (product, app_key)：把这条提交的轴带上，
                # 否则收费侧只能吃列默认值 cenkor-admin，实例按自身轴下单会算成 0 元。
                product=submission.product,
                pricing=price_payload,
            )
            pricing_saved = any(bool(r) for r in results)
        except Exception as _pe:
            log.warning("store.submit_pricing_fail", app_key=app_key, error=str(_pe))

    # 通知所有有审核权限的管理员（闸门与审核端点用同一个码，不再借 rbac:role:write）
    try:
        from cenkor_admin.apps.notification.models import Notification
        from cenkor_admin.apps.rbac.models import Permission, RolePermission, UserRole
        _pid = (await db.execute(
            select(Permission.id).where(Permission.code == "store:review")
        )).scalar_one_or_none()
        if _pid:
            _role_ids = (await db.execute(
                select(RolePermission.role_id).where(RolePermission.permission_id == _pid)
            )).scalars().all()
            _user_ids = (await db.execute(
                select(UserRole.user_id).where(UserRole.role_id.in_(_role_ids)).distinct()
            )).scalars().all()
            for _uid in _user_ids:
                db.add(Notification(
                    user_id=_uid, type="system",
                    title=f"新应用待审核：{name}",
                    body=f"开发者 {dev.display_name} 提交了「{name}」v{version}，请前往应用商店审核。",
                    link="/system/apps",
                    payload={"submission_id": submission.id, "app_key": app_key},
                ))
            await db.commit()
    except Exception as _ne:
        log.warning("store.submit_notification_fail", error=str(_ne))

    return {
        "id": submission.id,
        "app_key": submission.app_key,
        "status": submission.status,
        "pricing_submitted": price_payload is not None,
        "pricing_saved": pricing_saved,
    }


@router.post("/submissions/batch-review")
async def batch_review_submissions(
    body: dict,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.review", "store:review")),
):
    """管理员批量审核应用：一次通过 / 驳回多条待审核提交。

    body: ``{ids: [int], action: 'approve'|'reject', note?: str}``。
    逐条处理，仅对处于 ``pending`` 的提交生效；不存在或非 pending 的记入 ``skipped``
    而不中断其它条目（部分成功语义，返回明细供前端展示进度与跳过原因）。
    """
    ids = body.get("ids") or []
    action = body.get("action")
    note = body.get("note", "")
    if action not in ("approve", "reject"):
        raise HTTPException(400, "action 必须是 approve 或 reject")
    # 去重 + 只保留整数 id，屏蔽畸形输入
    try:
        unique_ids = sorted({int(i) for i in ids})
    except (TypeError, ValueError):
        raise HTTPException(400, "ids 必须是提交 id 的整数数组") from None
    if not unique_ids:
        raise HTTPException(400, "ids 不能为空")

    rows = (await db.execute(
        select(store_models.AppSubmission).where(store_models.AppSubmission.id.in_(unique_ids))
    )).scalars().all()
    found = {r.id: r for r in rows}

    now = datetime.now(UTC)
    updated: list[int] = []
    skipped: list[dict] = []
    for sid in unique_ids:
        sub = found.get(sid)
        if sub is None:
            skipped.append({"id": sid, "reason": "提交记录不存在"})
            continue
        if sub.status != "pending":
            skipped.append({"id": sid, "reason": f"当前状态为 {sub.status}，非待审核"})
            continue
        sub.status = "approved" if action == "approve" else "rejected"
        sub.review_note = note
        sub.reviewed_by = _.id
        sub.reviewed_at = now
        updated.append(sid)

    await db.commit()
    return {
        "action": action,
        "updated": len(updated),
        "ids": updated,
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


@router.post("/submissions/batch-publish")
async def batch_publish_submissions(
    body: dict,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.publish", "store:review")),
):
    """管理员批量上架：把多条已通过(approved)的提交一次性放入对外目录。

    body: ``{ids: [int]}``。逐条处理，仅对 ``approved`` 且包文件存在的提交生效；
    不存在 / 状态不符 / 包缺失 / 已撤回的记录记入 ``skipped``，不中断其它条目。
    """
    ids = body.get("ids") or []
    try:
        unique_ids = sorted({int(i) for i in ids})
    except (TypeError, ValueError):
        raise HTTPException(400, "ids 必须是提交 id 的整数数组") from None
    if not unique_ids:
        raise HTTPException(400, "ids 不能为空")

    rows = (await db.execute(
        select(store_models.AppSubmission).where(store_models.AppSubmission.id.in_(unique_ids))
    )).scalars().all()
    found = {r.id: r for r in rows}

    now = datetime.now(UTC)
    updated: list[int] = []
    skipped: list[dict] = []
    for sid in unique_ids:
        sub = found.get(sid)
        if sub is None:
            skipped.append({"id": sid, "reason": "提交记录不存在"})
            continue
        if sub.status != "approved":
            skipped.append({"id": sid, "reason": f"当前状态为 {sub.status}，非已通过"})
            continue
        if not sub.file_path or not os.path.exists(sub.file_path):
            skipped.append({"id": sid, "reason": "包文件缺失"})
            continue
        if sub.yanked_at is not None:
            skipped.append({"id": sid, "reason": "已撤回上架，请单独重新上架"})
            continue
        sub.status = "published"
        sub.yanked_at = None
        if sub.published_at is None:
            sub.published_at = now
        updated.append(sid)
        log.info("store.app_published", app=sub.app_key, version=sub.version, product=sub.product)

    await db.commit()
    return {
        "updated": len(updated),
        "ids": updated,
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


@router.post("/submissions/{submission_id}/review")
async def review_submission(
    submission_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.review", "store:review")),
):
    """管理员审核应用"""
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub:
        raise HTTPException(404, "提交记录不存在")

    action = body.get("action")  # approve / reject
    note = body.get("note", "")

    if action == "approve":
        sub.status = "approved"
    elif action == "reject":
        sub.status = "rejected"
    else:
        raise HTTPException(400, "action 必须是 approve 或 reject")

    sub.review_note = note
    sub.reviewed_by = _.id
    sub.reviewed_at = datetime.now(UTC)
    await db.commit()
    return {"id": sub.id, "status": sub.status}


@router.post("/submissions/{submission_id}/publish")
async def publish_submission(
    submission_id: int,
    body: dict | None = None,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.publish", "store:review")),
):
    """上架：把「审核通过」的包放入对外目录并可被授权下载。

    审核与上架分离 —— 审核只判内容合规，上架才决定对外可见与可下载。
    上架同时可带 changelog（本版更新日志），门户详情页与实例更新弹窗共用。
    """
    body = body or {}
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub:
        raise HTTPException(404, "提交记录不存在")
    if sub.status not in ("approved", "published"):
        raise HTTPException(400, f"只有审核通过(approved)的提交可以上架，当前为 {sub.status}")
    if not sub.file_path or not os.path.exists(sub.file_path):
        raise HTTPException(409, "包文件缺失，无法上架；请重新提交或联系开发者")
    if sub.yanked_at is not None and body.get("republish") is not True:
        raise HTTPException(400, "该版本已被撤回上架，如需重新上架请带 republish=true")

    note = str(body.get("changelog") or "").strip()
    if note:
        sub.changelog = note
    sub.status = "published"
    sub.yanked_at = None
    if sub.published_at is None:
        sub.published_at = datetime.now(UTC)
    log.info("store.app_published", app=sub.app_key, version=sub.version, product=sub.product)
    await db.commit()
    return {
        "id": sub.id, "app_key": sub.app_key, "version": sub.version,
        "product": sub.product, "status": sub.status,
        "published_at": _stamp(sub.published_at),
    }


@router.post("/submissions/{submission_id}/yank")
async def yank_submission(
    submission_id: int,
    body: dict | None = None,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.publish", "store:review")),
):
    """撤回上架：只阻止**新的**下载/安装，已装实例继续运行、不再收到该版本更新。

    不删包、不删行、不动历史版本：撤回后仍可用 republish=true 复原，
    且一旦有客户已装，审计链必须保留「谁在什么时候撤回了哪一版」。
    """
    body = body or {}
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub:
        raise HTTPException(404, "提交记录不存在")
    if sub.yanked_at is not None:
        raise HTTPException(409, "该版本已撤回上架")
    reason = str(body.get("reason") or "").strip()
    sub.yanked_at = datetime.now(UTC)
    sub.status = "yanked"
    if reason:
        sub.review_note = ((sub.review_note or "") + f"\n[撤回上架] {reason}").strip()
    log.warning("store.app_yanked", app=sub.app_key, version=sub.version, reason=reason)
    await db.commit()
    return {
        "id": sub.id, "app_key": sub.app_key, "version": sub.version,
        "status": sub.status, "yanked_at": _stamp(sub.yanked_at), "reason": reason,
    }


@router.get("/submissions/{submission_id}/review-bundle")
async def submission_review_bundle(
    submission_id: int,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.review", "store:review")),
):
    """审核材料：manifest 关键契约 + 权限/菜单清单 + 迁移静态扫描 + 包指纹。

    审核页不再需要人工解压：这里一次性给出「这个包会往客户库写什么、
    要哪些权限、包体是不是提交时那份」。
    """
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub:
        raise HTTPException(404, "提交记录不存在")
    manifest = _manifest_dict(sub.manifest_data)
    size = os.path.getsize(sub.file_path) if sub.file_path and os.path.exists(sub.file_path) else None
    # 包若还在盘上，重算一次 SHA 与库里的 file_hash 比对（落盘后被替换这件事必须能发现）
    sha_now = None
    if size is not None:
        h = hashlib.sha256()
        with open(sub.file_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        sha_now = h.hexdigest()
    prev = (await db.execute(
        select(store_models.AppSubmission)
        .where(
            store_models.AppSubmission.product == sub.product,
            store_models.AppSubmission.app_key == sub.app_key,
            store_models.AppSubmission.id != sub.id,
        )
        .order_by(store_models.AppSubmission.id.desc())
    )).scalars().first()
    prev_manifest = _manifest_dict(prev.manifest_data) if prev else {}
    prev_perms = {
        (p or {}).get("code") for p in (prev_manifest.get("permissions") or []) if isinstance(p, dict)
    }
    perms = [p for p in (manifest.get("permissions") or []) if isinstance(p, dict)]
    return {
        "id": sub.id,
        "app_key": sub.app_key,
        "product": sub.product,
        "version": sub.version,
        "status": sub.status,
        "schema_version": sub.schema_version,
        "min_core_version": sub.min_core_version,
        "changelog": sub.changelog,
        "file_sha256": sub.file_hash,
        "file_sha256_now": sha_now,
        "file_hash_ok": bool(sub.file_hash and sha_now and sub.file_hash == sha_now),
        "file_size": size,
        "published_at": _stamp(sub.published_at),
        "yanked_at": _stamp(sub.yanked_at),
        "permissions": perms,
        "menus": manifest.get("menus") or [],
        "data": manifest.get("data") or {},
        "tasks": manifest.get("tasks") or {},
        "dependencies": manifest.get("dependencies") or [],
        "scan": manifest.get("_scan") or {},
        "manifest_diff": {
            "prev_version": prev.version if prev else None,
            "added_permissions": sorted(
                {p.get("code") for p in perms} - {c for c in prev_perms if c}
            ),
            "removed_permissions": sorted(
                {c for c in prev_perms if c} - {p.get("code") for p in perms}
            ),
        },
    }


@router.delete("/submissions/{submission_id}", status_code=204)
async def withdraw_submission(
    submission_id: int,
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """开发者撤回自己的提交（pending / approved / rejected 状态可撤回；installed 不可撤回）。"""
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub:
        raise HTTPException(404, "提交记录不存在")

    # 权限检查：管理员可撤回任何；portal 只能撤回自己的
    if auth["user_type"] == "portal":
        dev = (await db.execute(
            select(store_models.Developer).where(
                store_models.Developer.user_id == auth["user_id"]
            )
        )).scalar_one_or_none()
        if not dev or dev.id != sub.developer_id:
            raise HTTPException(403, "无权操作此提交")

    if sub.status == "installed":
        raise HTTPException(400, "已安装的应用无法撤回，请联系管理员卸载")

    # 清理 ZIP 文件
    if sub.file_path and os.path.exists(sub.file_path):
        with contextlib.suppress(Exception):
            os.remove(sub.file_path)

    await db.delete(sub)
    await db.commit()
    return None


@router.post("/submissions/{submission_id}/install")
async def install_submission(
    submission_id: int,
    db: AsyncSession = Depends(get_db),
    _: auth_models.User = Depends(_require_any("app.store.review", "store:review")),
):
    """安装已审核通过（或曾安装过）的应用。

    ``approved`` = 首次安装；``installed`` = 重装（应用被卸载后再次安装）。
    必须与 ``public_store_apps`` 的取数条件 ``status in ("approved", "installed")``
    保持一致 —— 否则商店里显示「可安装」的条目点下去会被这里 400 拒绝。
    """
    sub = await db.get(store_models.AppSubmission, submission_id)
    if not sub or sub.status not in ("approved", "published", "installed"):
        raise HTTPException(400, "应用未审核通过")

    # 检查 ZIP 文件存在
    if not sub.file_path or not os.path.exists(sub.file_path):
        raise HTTPException(400, "ZIP 文件不存在，请重新上传")

    # 主题按当前站点安装（分站各装各的，互不影响）；应用仍装到平台全局。
    site_id = current_site_id() or 1

    # 主题模板包：目标是 cms_templates，不是 apps 目录。
    # 商店里点「安装」时若走应用安装链路会报「ZIP 包缺少 manifest.py」。
    if sub.dev_method == "theme":
        from cenkor_admin.apps.cms import theme_install as _ti
        from cenkor_admin.apps.cms import theme_package as _tp

        try:
            raw = Path(sub.file_path).read_bytes()
            raw_files, too_big = _ti.unzip_theme_package(raw)
        except (OSError, ValueError) as exc:
            raise HTTPException(400, f"主题包读取失败：{exc}") from exc

        check = _tp.validate_package(raw_files, expected_key=sub.app_key, require_manifest=True)
        errors = too_big + check.errors
        if errors:
            raise HTTPException(
                400,
                {
                    "message": f"{len(errors)} 个文件未通过校验，已整体拒绝",
                    "errors": errors,
                    "warnings": check.warnings,
                },
            )
        result = await _ti.install_theme_files(
            db, site_id=site_id, theme=sub.app_key, files=dict(check.files), overwrite=True
        )
        log.info(
            "store.theme_installed",
            app_key=sub.app_key,
            version=sub.version,
            written=result.get("written"),
        )
        return {
            "ok": True,
            "app_key": sub.app_key,
            "version": sub.version,
            "mode": "theme",
            "site_id": site_id,
            "written": result.get("written"),
            "skipped": result.get("skipped"),
            "warnings": check.warnings,
        }

    # 解压到 apps 目录（兼容 ZIP 根目录或单层子目录打包）
    _guard_against_shadowed_source(sub.app_key)
    app_dir = APPS_DIR / sub.app_key
    try:
        with zipfile.ZipFile(sub.file_path, "r") as zf:
            _extract_app_zip(zf, app_dir)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"解压失败: {e}")

    # 处理前端资源：复制 frontend/dist/ → static/apps/{key}/
    has_frontend = False
    frontend_src = app_dir / "frontend" / "dist"
    if frontend_src.exists():
        target_dir = FRONTEND_STATIC_DIR / sub.app_key
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(frontend_src, target_dir)
        has_frontend = True
        log.info("store.frontend_copied", key=sub.app_key, target=str(target_dir))

    # 处理数据库迁移文件：拷贝 ZIP 中的 alembic/versions/*.py
    _copy_migration_files(app_dir, sub.app_key)

    # H5 前台静态产物（frontend/h5/ → static/apps/{key}/h5/，须在 frontend/dist 复制之后）
    _copy_h5_bundle(app_dir, sub.app_key)

    # 立即执行数据库迁移（安装时建表，无需重启）
    warnings: list[str] = []
    try:
        from alembic.config import Config

        from alembic import command
        _alembic_cfg = Config(
            str(Path(__file__).resolve().parent.parent.parent.parent.parent / "alembic.ini")
        )
        # 必须用 heads（复数）：公开链与闭源链是两个 head，
        # 单数 head 在多 head 图上会抛 MultipleHeads，安装即失败。
        command.upgrade(_alembic_cfg, "heads")
        log.info("store.migration_upgrade_ok", app_key=sub.app_key)
    except Exception as e:
        # 迁移失败 == 表没建出来，不能当装成功（理由同 install_app_from_zip）。
        log.error("store.migration_upgrade_fail", app_key=sub.app_key, error=str(e))
        warnings.append("数据库迁移失败，数据表可能未创建，详见服务端日志")

    # 更新状态
    sub.status = "installed"

    # 自动安装（注册权限/菜单）
    try:
        from cenkor_admin.apps.system.app_registry import install_app
        await install_app(db, sub.app_key)
    except Exception as e:
        log.warning("store.install.auto_failed", app_key=sub.app_key, error=str(e))
        raise HTTPException(500, "应用注册失败，详见服务端日志")

    # 动态注册 API 路由（无需重启后端）
    route_registered = False
    try:
        from cenkor_admin.api.v1 import register_app_router
        route_registered = register_app_router(sub.app_key)
        if not route_registered and (app_dir / "router.py").exists():
            warnings.append("API 路由注册失败，请检查 router.py 中的 import 路径")
    except Exception as e:
        log.warning("store.route_register_failed", app_key=sub.app_key, error=str(e))
        warnings.append("API 路由注册异常，详见服务端日志")

    # 更新 has_frontend 标记
    installed_row = (await db.execute(
        select(InstalledApp).where(InstalledApp.key == sub.app_key)
    )).scalar_one_or_none()
    if installed_row:
        installed_row.has_frontend = has_frontend

    await db.commit()
    return {
        "ok": True,
        "app_key": sub.app_key,
        "has_frontend": has_frontend,
        "route_registered": route_registered,
        "warnings": warnings,
    }


# ============================================================
# 工具函数
# ============================================================

# alembic 迁移文件目录
ALEMBIC_VERSIONS_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent / "alembic" / "versions"


def _guard_against_shadowed_source(app_key: str) -> None:
    """安装前检查：外置目录已有同名应用源码时拒绝安装。

    ``cenkor_admin.apps`` 的 ``__path__`` 是【内置目录在前、外置目录在后】，
    而商店安装落盘到内置目录 —— 于是一份陈旧的安装副本会从此遮蔽外置那份
    维护中的源码：改外置代码不生效，运行时拿到的是包里的旧 API。
    实例（2026-10-08）：payment 1.0.0 装进内置目录后，外置 payment 已有的
    ``detect_terminal`` 终端选路在 commerce 下单时报 AttributeError。

    只拦「外置有源码 + 要装到内置」这一种重叠；客户实例上没手工维护的外置
    源码，正常安装不受影响。
    """
    external_dir = EXTERNAL_APPS_DIR / app_key
    if not external_dir.is_dir():
        return
    raise HTTPException(
        409,
        f"「{app_key}」的源码在外置目录 backend/src/apps/{app_key}/，"
        f"而商店安装会写到内置目录 backend/src/cenkor_admin/apps/{app_key}/；"
        "内置副本优先级更高，装完会遮蔽外置源码（改了不生效、运行时拿到旧 API）。"
        "请先把外置目录改名或移除，或直接更新外置源码后重装。",
    )


def _extract_app_zip(zf: zipfile.ZipFile, app_dir: Path) -> None:
    """解压 App ZIP，自动剥离单层根目录（如 my_todo/manifest.py）。

    安全约束（防路径穿越 / zip bomb）：
    - 拒绝绝对路径、盘符、`..` 等可能越出 app_dir 的条目；
    - 条目数、单文件解压大小、解压总大小均设上限；
    - 先完成全部校验，再删除旧目录并落盘，避免半途失败留下脏状态。
    """
    names = [n for n in zf.namelist() if n and not n.endswith("/")]
    if not names:
        raise HTTPException(400, "ZIP 包为空")
    if len(names) > MAX_ZIP_ENTRIES:
        raise HTTPException(400, f"ZIP 内文件条目过多（超过 {MAX_ZIP_ENTRIES}）")

    if "manifest.py" in names:
        prefix = ""
    else:
        manifest_paths = [n for n in names if n.endswith("manifest.py")]
        if not manifest_paths:
            raise HTTPException(400, "ZIP 包缺少 manifest.py")
        manifest_path = min(manifest_paths, key=len)
        prefix = manifest_path[: -len("manifest.py")]

    app_dir_resolved = app_dir.resolve()
    entries: list[tuple[str, str, Path]] = []
    total_size = 0
    for name in names:
        if prefix and not name.startswith(prefix):
            continue
        rel = name[len(prefix):] if prefix else name
        if not rel:
            continue
        rel_norm = rel.replace("\\", "/")
        parts = rel_norm.split("/")
        if rel_norm.startswith("/") or ":" in parts[0] or ".." in parts:
            raise HTTPException(400, f"ZIP 含非法路径条目: {rel}")
        target = (app_dir / rel).resolve()
        if app_dir_resolved not in target.parents:
            raise HTTPException(400, f"ZIP 含越界路径条目: {rel}")
        info = zf.getinfo(name)
        if info.is_dir():
            continue
        if info.file_size > MAX_ZIP_FILE_SIZE:
            raise HTTPException(400, f"ZIP 内单文件解压后过大: {rel}")
        total_size += info.file_size
        entries.append((name, rel, target))

    if total_size > MAX_ZIP_TOTAL_SIZE:
        raise HTTPException(400, "ZIP 解压总大小超限（疑似 zip bomb）")

    if app_dir.exists():
        shutil.rmtree(app_dir)
    app_dir.mkdir(parents=True)

    for name, rel, target in entries:
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(name) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def _migration_revision_exists(revision_id: str) -> bool:
    """检查 revision ID 是否已存在于平台迁移目录。"""
    import re
    pattern = re.compile(
        rf"""revision(?:\s*:\s*str)?\s*=\s*['\"]{re.escape(revision_id)}['\"]"""
    )
    # 必须递归：闭源迁移落在 versions/closed/ 等子目录，只扫根目录会把已存在的
    # 闭源迁移判成「不存在」→ 重复拷贝 → alembic duplicate revision 直接失败。
    for f in ALEMBIC_VERSIONS_DIR.rglob("*.py"):
        if "__pycache__" in f.parts:
            continue
        try:
            if pattern.search(f.read_text(encoding="utf-8")):
                return True
        except OSError:
            continue
    return False


def _read_migration_revision(path: Path) -> str | None:
    import re
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"""revision(?:\s*:\s*str)?\s*=\s*['\"]([^'\"]+)['\"]""", content)
    return m.group(1) if m else None


def _read_migration_down_revision(path: Path) -> str | None:
    """读取迁移声明的 down_revision（父节点）；未声明或为 None 时返回 None。"""
    import re
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(
        r"""down_revision(?:\s*:\s*[^=\n]+)?\s*=\s*['\"]([^'\"]+)['\"]""", content
    )
    return m.group(1) if m else None


def _rewrite_migration_down_revision(content: str, head: str) -> str:
    """把迁移源码里的 down_revision 改写为 head（只改第一处赋值）。"""
    import re
    pattern = re.compile(
        r"""(down_revision(?:\s*:\s*[^=\n]+)?\s*=\s*)(?:['\"][^'\"]*['\"]|None)"""
    )
    return pattern.sub(lambda m: m.group(1) + repr(head), content, count=1)


def _current_migration_head() -> str | None:
    """返回平台迁移目录当前的唯一 head；无迁移或链条已分叉（多个 head）时返回 None。

    用 alembic 自身的 ScriptDirectory 解析，避免正则漏判 depends_on / 多值 down_revision。
    直接传绝对路径的 script_location（即 alembic/ 目录），不读 alembic.ini —— 因为其
    script_location=alembic 是相对 CWD 解析的，进程 CWD 不同会取错目录。
    """
    try:
        from alembic.script import ScriptDirectory
        heads = ScriptDirectory(str(ALEMBIC_VERSIONS_DIR.parent)).get_heads()
    except Exception as e:
        log.warning("store.migration_head_failed", error=str(e))
        return None
    if len(heads) == 1:
        return heads[0]
    log.warning("store.migration_head_ambiguous", heads=list(heads))
    return None


# 闭源迁移子目录：ZIP 内 alembic/versions/<name>/*.py 属于闭源支线（与
# scripts/check-migration-graph.py 的 CLOSED_DIR_NAMES 对应）。
# 安装时**原样**落到客户平台 alembic/versions/<name>/：保留文件名、不改 down_revision
# （根迁移锚定公开链固定节点，见 CLOSED_ANCHORS）。闭源迁移绝不能拷进公开 versions/
# 根目录或重挂到平台当前 head —— 那等于把闭源链混进公开链。
CLOSED_MIGRATION_DIRS = ("closed", "crm", "erp", "mes", "collect")


def _copy_closed_migrations(migration_src: Path, app_key: str) -> int:
    """把 ZIP 中 alembic/versions/<闭源目录>/*.py 原样拷贝到平台同名闭源目录。"""
    copied = 0
    for dname in CLOSED_MIGRATION_DIRS:
        sub = migration_src / dname
        if not sub.is_dir():
            continue
        dst_dir = ALEMBIC_VERSIONS_DIR / dname
        dst_dir.mkdir(parents=True, exist_ok=True)
        for f in sorted(sub.glob("*.py")):
            if f.name.startswith("_"):
                continue
            revision_id = _read_migration_revision(f)
            if revision_id and _migration_revision_exists(revision_id):
                log.info("store.migration_skipped", revision=revision_id,
                         app_key=app_key, chain=dname)
                continue
            dst = dst_dir / f.name
            if dst.exists():
                # 同名不同 revision（极端情况）：加时间前缀避免覆盖已有闭源迁移
                dst = dst_dir / f"{datetime.now():%Y%m%d_%H%M%S}_{app_key}_{f.name}"
            shutil.copy2(f, dst)
            log.info("store.closed_migration_copied", src=f"{dname}/{f.name}",
                     dst=f"{dst_dir.name}/{dst.name}", app_key=app_key,
                     revision=revision_id)
            copied += 1
    return copied


def _copy_h5_bundle(app_dir: Path, app_key: str) -> bool:
    """将 ZIP 内的 frontend/h5/ 复制到 static/apps/{key}/h5/（没有则跳过）。

    闭源应用（如 mall）的 H5 前台随包分发已构建的静态产物：
      frontend/h5/dist/       独立域名根路径版
      frontend/h5/dist_shop/  后台域名 /shop/ 子路径版
      frontend/h5/deploy_mall_h5.sh + DEPLOY.md  部署脚本与说明
    安装后落在 static/apps/{key}/h5/，客户无需构建，按 DEPLOY.md 执行部署脚本即可。
    必须在 frontend/dist 复制（会清空 static/apps/{key}/）之后调用。
    """
    h5_src = app_dir / "frontend" / "h5"
    if not h5_src.is_dir():
        return False
    target_dir = FRONTEND_STATIC_DIR / app_key / "h5"
    if target_dir.exists():
        shutil.rmtree(target_dir)
    shutil.copytree(h5_src, target_dir)
    log.info("store.h5_bundle_copied", key=app_key, target=str(target_dir))
    return True


def _copy_migration_files(app_dir: Path, app_key: str) -> None:
    """将 ZIP 中 alembic/versions 的迁移安装到平台迁移目录（跳过已存在的 revision）。

    分两条互不相干的链：
      · 闭源迁移（alembic/versions/closed/ 等闭源目录）：原样落盘到平台同名闭源目录，
        不改文件名、不改 down_revision（闭源支线锚点固定在公开链上）。
      · 公开迁移（alembic/versions/*.py 顶层文件）：沿用原有「重挂」逻辑 ——
        App 迁移在开发期生成时记录的 down_revision 是「当时的平台 head」，
        拷贝时把「指向 App 外部」的 down_revision 重定向到安装时刻的平台当前 head，
        避免多个 App 各自挂旧 head 分叉；App 内部链保持不变。
    """
    migration_src = app_dir / "alembic" / "versions"
    if not migration_src.exists():
        return

    if _copy_closed_migrations(migration_src, app_key):
        log.info("store.closed_migration_done", app_key=app_key)

    # 1) 先筛出本次要落盘的公开迁移（已存在 revision 的跳过）—— 必须在拷贝前完成
    files: list[Path] = []
    app_revisions: set[str] = set()
    for f in sorted(migration_src.iterdir()):
        if f.suffix != ".py" or f.name.startswith("_"):
            continue
        revision_id = _read_migration_revision(f)
        if revision_id and _migration_revision_exists(revision_id):
            log.info("store.migration_skipped", revision=revision_id, app_key=app_key)
            continue
        files.append(f)
        if revision_id:
            app_revisions.add(revision_id)
    if not files:
        return

    # 2) 取「拷贝之前」平台链的当前 head，作为这批迁移的新挂载点
    head = _current_migration_head()

    # 3) 落盘，必要时重定向 down_revision
    for f in files:
        content = None
        down = _read_migration_down_revision(f)
        if head and down not in app_revisions and down != head:
            content = _rewrite_migration_down_revision(
                f.read_text(encoding="utf-8"), head
            )
        dst = ALEMBIC_VERSIONS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{app_key}_{f.name}"
        if content is None:
            shutil.copy2(f, dst)
        else:
            dst.write_text(content, encoding="utf-8")
        log.info("store.migration_copied", src=f.name, dst=dst.name, rebased_to=head)


def _parse_manifest(content: str) -> dict | None:
    """安全解析 manifest.py 内容"""
    try:
        # 提取 MANIFEST 关键字段（正则提取，不执行代码）
        import re
        result = {}

        # 提取 key
        m = re.search(r'key\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["key"] = m.group(1)

        # 提取 name
        m = re.search(r'name\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["name"] = m.group(1)

        # 提取 version
        m = re.search(r'version\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["version"] = m.group(1)

        # 提取 author
        m = re.search(r'author\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["author"] = m.group(1)

        # 提取 description
        m = re.search(r'description\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["description"] = m.group(1)

        # 提取 icon
        m = re.search(r'icon\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["icon"] = m.group(1)

        # 提取 category
        m = re.search(r'category\s*=\s*["\']([^"\']+)["\']', content)
        if m: result["category"] = m.group(1)

        # 提取 permissions_required 列表
        m = re.search(r'permissions_required\s*=\s*\[(.*?)\]', content, re.DOTALL)
        if m:
            perms = re.findall(r'["\']([^"\']+)["\']', m.group(1))
            result["permissions_required"] = perms

        # 提取 menus（简化提取）
        menus_match = re.search(r'menus\s*=\s*\[(.*?)\]\s*\)', content, re.DOTALL)
        if menus_match:
            result["menus_raw"] = menus_match.group(0)[:500]  # 保留原始内容

        return result if result.get("key") else None
    except Exception:
        return None


# ============================================================
# 通用安装入口（商店安装 / 云端授权安装共用）
# ============================================================

async def install_app_from_zip(
    db: AsyncSession, app_key: str, zip_path: Path
) -> dict[str, Any]:
    """从 ZIP 安装应用到 apps/ 目录。

    与 `install_submission` 的处理步骤一致（解压 → 前端资源 → 迁移文件 →
    alembic upgrade → install_app 注册 → 动态路由），差别只在于包来源：
    商店安装取自 submission.file_path，云端授权安装取自本地临时副本。

    返回 {has_frontend, route_registered, warnings}。
    """
    if not zip_path.exists():
        raise HTTPException(400, "ZIP 文件不存在")

    # 路径注入防御（CodeQL py/path-injection）：白名单正则 + realpath 包含性校验，
    # 下游统一使用净化后的 app_dir / safe_key，不再拿原始 app_key 拼路径。
    if not KEY_RE.match(app_key):
        raise HTTPException(400, f"非法应用 key（须匹配 ^[a-z][a-z0-9_]{{1,63}}$）: {app_key}")
    apps_root = os.path.realpath(APPS_DIR)
    app_dir = Path(os.path.realpath(os.path.join(apps_root, app_key)))
    if not _within(apps_root, app_dir):
        raise HTTPException(400, f"应用 key 越出安装目录: {app_key}")
    safe_key = app_dir.name

    _guard_against_shadowed_source(safe_key)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            _extract_app_zip(zf, app_dir)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"解压失败: {e}") from e

    # 前端资源：frontend/dist → static/apps/{key}/
    has_frontend = False
    frontend_src = app_dir / "frontend" / "dist"
    if frontend_src.exists():
        target_dir = FRONTEND_STATIC_DIR / safe_key
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(frontend_src, target_dir)
        has_frontend = True

    # 数据库迁移文件
    _copy_migration_files(app_dir, safe_key)

    # H5 前台静态产物（frontend/h5/ → static/apps/{key}/h5/，须在 frontend/dist 复制之后）
    _copy_h5_bundle(app_dir, safe_key)
    warnings: list[str] = []
    try:
        from alembic.config import Config

        from alembic import command

        _alembic_cfg = Config(
            str(Path(__file__).resolve().parent.parent.parent.parent.parent / "alembic.ini")
        )
        command.upgrade(_alembic_cfg, "heads")
        log.info("store.migration_upgrade_ok", app_key=app_key)
    except Exception as e:
        # 迁移失败 == 表没建出来。绝不能只 warning 就当装成功：否则界面显示「已安装」，
        # 而接口一访问就报 relation does not exist。故用 error 级日志并显式回报给调用方。
        log.error("store.migration_upgrade_fail", app_key=app_key, error=str(e))
        warnings.append("数据库迁移失败，数据表可能未创建，详见服务端日志")

    try:
        from cenkor_admin.apps.system.app_registry import install_app

        await install_app(db, safe_key)
    except Exception as e:
        log.warning("store.install.auto_failed", app_key=app_key, error=str(e))
        # 同 install_submission：异常原文只进日志，不回给客户端（CodeQL py/stack-trace-exposure）
        raise HTTPException(500, "应用注册失败，详见服务端日志") from e

    route_registered = False
    try:
        from cenkor_admin.api.v1 import register_app_router

        route_registered = register_app_router(safe_key)
        if not route_registered and (app_dir / "router.py").exists():
            warnings.append("API 路由注册失败，请检查 router.py 中的 import 路径")
    except Exception as e:
        log.warning("store.route_register_failed", app_key=app_key, error=str(e))
        warnings.append("API 路由注册异常，详见服务端日志")

    installed_row = (await db.execute(
        select(InstalledApp).where(InstalledApp.key == safe_key)
    )).scalar_one_or_none()
    if installed_row:
        installed_row.has_frontend = has_frontend

    await db.commit()
    log.info("store.installed_from_zip", app_key=app_key, has_frontend=has_frontend)
    return {
        "has_frontend": has_frontend,
        "route_registered": route_registered,
        "warnings": warnings,
    }

# ============================================================
# 应用富介绍（开发者后台编辑 / 门户详情读取）
# ============================================================

_INTRO_MAX_HTML = 200_000
_INTRO_MAX_UPLOAD = 8 * 1024 * 1024


def _clean_str_list(value, limit=50):
    """把用户传入的字符串数组清洗为去空、限长列表；非 list 视为未提供。"""
    if not isinstance(value, list):
        return None
    out = []
    for x in value:
        item = str(x).strip()
        if item:
            out.append(item[:500])
        if len(out) >= limit:
            break
    return out


def _strip_html_block(s: str, tag: str) -> str:
    """线性扫描剥离 <tag ...>...</tag> 块（大小写不敏感）。

    不用正则：`<tag.*?</tag>` 类惰性量词在大量未闭合标签头重复时会退化出
    多项式复杂度（CodeQL py/polynomial-redos）。未闭合的块原样保留。
    """
    low = s.lower()
    opener = "<" + tag
    closer = "</" + tag
    # 快速路径：全文没有闭合标签时不可能剥离任何块，直接返回（避免大量
    # 未闭合标签头重复时逐个开标签向后扫描的 O(n²) 开销）。
    if closer not in low:
        return s
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        j = low.find(opener, i)
        if j < 0:
            out.append(s[i:])
            break
        k = j + len(opener)
        # 标签名必须到此为止（后接空白 / '/' / '>'），避免误伤 <scriptx 之类
        if k < n and low[k] not in " \t\r\n\f/>":
            out.append(s[i:k])
            i = k
            continue
        gt = low.find(">", k)
        if gt < 0:
            out.append(s[i:])
            break
        close = low.find(closer, gt + 1)
        end = -1
        while close >= 0:
            end = low.find(">", close + len(closer))
            if end >= 0 and not low[close + len(closer):end].strip():
                break
            close = low.find(closer, close + len(closer))
        if close < 0:
            # 没有匹配的闭合标签：保留开标签继续往后找（与正则不匹配的行为一致）
            out.append(s[i:gt + 1])
            i = gt + 1
            continue
        out.append(s[i:j])
        i = end + 1
    return "".join(out)


def _clean_long_html(value):
    """富文本 HTML 纵深防御：体积上限 + 剥离 script/iframe/on* /javascript:。

    真正的 XSS 边界在渲染端（门户用 DOMPurify 净化后再 v-html）；这里的剥离只是避免
    库内长期存着明显的可执行片段。剥离一律用线性扫描/无重叠量词，避免多项式
    ReDoS（CodeQL py/polynomial-redos）。
    """
    if value is None:
        return None
    import re as _re
    s = str(value)
    if len(s) > _INTRO_MAX_HTML:
        s = s[:_INTRO_MAX_HTML]
    s = _strip_html_block(s, "script")
    s = _strip_html_block(s, "iframe")
    s = _re.sub(r'(?i)\son[a-z]+\s*=\s*"[^"]*"', '', s)
    s = _re.sub(r"(?i)\son[a-z]+\s*=\s*'[^']*'", '', s)
    s = _re.sub(r'(?i)\son[a-z]+\s*=\s*[^\s>]+', '', s)
    s = _re.sub(r'(?i)javascript:', '', s)
    return s


async def _assert_intro_access(db: AsyncSession, auth: dict, product: str, app_key: str) -> None:
    """管理员可编辑任意应用介绍；portal 开发者只能编辑自己提交过的 (product, app_key)。"""
    if auth["user_type"] == "admin":
        return
    dev = (await db.execute(
        select(store_models.Developer).where(store_models.Developer.user_id == auth["user_id"])
    )).scalar_one_or_none()
    if not dev:
        raise HTTPException(403, "请先注册为开发者")
    has = (await db.execute(
        select(store_models.AppSubmission.id).where(
            store_models.AppSubmission.developer_id == dev.id,
            store_models.AppSubmission.product == product,
            store_models.AppSubmission.app_key == app_key,
        ).limit(1)
    )).scalar_one_or_none()
    if not has:
        raise HTTPException(403, "无权编辑该应用的介绍")


@router.get("/intro/{app_key}", response_model=dict[str, Any])
async def get_app_intro(
    app_key: str,
    product: str = Query("cenkor-admin"),
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """读取某应用当前富介绍（供开发者后台编辑器回填）。"""
    await _assert_intro_access(db, auth, product, app_key)
    intro = await _get_intro(db, product, app_key)
    return {
        "product": product,
        "app_key": app_key,
        "summary": (intro.summary if intro else None) or "",
        "highlights": (intro.highlights if intro and intro.highlights else []) or [],
        "tags": (intro.tags if intro and intro.tags else []) or [],
        "screenshots": (intro.screenshots if intro and intro.screenshots else []) or [],
        "long_description": (intro.long_description if intro else None) or "",
        "updated_at": _stamp(intro.updated_at) if intro else None,
    }


@router.put("/intro/{app_key}", response_model=dict[str, Any])
async def put_app_intro(
    app_key: str,
    body: dict,
    product: str = Query("cenkor-admin"),
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """创建/更新某应用富介绍（按 (product, app_key) upsert）。"""
    await _assert_intro_access(db, auth, product, app_key)
    summary = (str(body.get("summary") or "").strip()[:500] or None)
    highlights = _clean_str_list(body.get("highlights")) or []
    tags = _clean_str_list(body.get("tags"), 10) or []
    screenshots = _clean_str_list(body.get("screenshots")) or []
    long_description = _clean_long_html(body.get("long_description"))

    intro = await _get_intro(db, product, app_key)
    if not intro:
        intro = store_models.AppIntro(product=product, app_key=app_key)
        db.add(intro)
    intro.summary = summary
    intro.highlights = highlights
    intro.tags = tags
    intro.screenshots = screenshots
    intro.long_description = long_description
    intro.updated_by = auth["user_id"]
    await db.commit()
    return {"ok": True, "product": product, "app_key": app_key}


@router.post("/media/upload", response_model=dict[str, Any])
async def store_media_upload(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    auth: dict = Depends(require_portal_or_admin),
):
    """富介绍配图上传。

    cms 的 /media/upload 需要 admin token，开发者（portal token）用不了；这里给商店域
    单独开一条接受 portal/admin token 的图片上传通道，复用统一 s3 driver。
    """
    if not file.filename:
        raise HTTPException(400, "缺少文件")
    content = await file.read()
    if not content:
        raise HTTPException(400, "空文件")
    if len(content) > _INTRO_MAX_UPLOAD:
        raise HTTPException(413, "图片过大（超过 8MB 上限）")
    ctype = file.content_type or "application/octet-stream"
    if not ctype.startswith("image/"):
        raise HTTPException(400, "仅支持图片文件")
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else "png"
    if ext not in {"png", "jpg", "jpeg", "gif", "webp"}:
        ext = "png"
    key = "app-intro/" + uuid.uuid4().hex + "." + ext
    bucket = await s3.public_bucket()
    await s3.ensure_bucket(bucket)
    await s3.upload_fileobj(bucket, key, io.BytesIO(content), ctype)
    url = await s3.public_url(bucket, key)
    log.info("store.intro_media_uploaded", key=key, user_type=auth["user_type"])
    return {"url": url, "key": key, "bucket": bucket}


# ============================================================
# 应用市场（官方目录浏览 / 授权码一键安装）
# 开源层实现；商业版的 commerce / cloud_router 是另一条带库表的链路。
# 放在文件末尾 include，避免与 market_router 内部的延迟导入形成环。
# ============================================================
from cenkor_admin.apps.system.market_router import router as market_router

router.include_router(market_router, prefix="/official", tags=["app-official"])
