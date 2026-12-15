"""AI 配置管理 API · 后台可视化配置的后端。

覆盖三件事：
1. **服务商**的增删改查（base_url / 密钥 / 超时 / 重试 / 自定义头）
2. **能力绑定**：chat / embedding / vision / image / rerank / asr / tts
   各自绑到哪个服务商的哪个模型、带什么参数
3. **连通性测试**：真的发一次最小请求，把「配了但连不上」在界面上暴露出来

两条安全约定：
- 密钥出接口永远只有掩码（``****a1b2``），编辑时原样回传掩码等于「不修改」
- 读要 ``cms:ai:read``，写要 ``cms:ai:manage``；超管自动放行
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user, require_permission
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms.ai import registry
from cenkor_admin.apps.cms.ai.models import CmsAiCapability, CmsAiProvider, CmsAiRoute
from cenkor_admin.apps.cms.ai.registry import CAPABILITIES, PARAM_SPECS, sanitize_params
from cenkor_admin.core.config import get_settings
from cenkor_admin.core.db import get_db
from cenkor_admin.core.llm import LLMClient, LLMError
from cenkor_admin.core.secrets import (
    decrypt_secret,
    encrypt_secret,
    is_masked_input,
    secret_hint,
)

# rerank 连通性测试样本：一对「该命中 / 不该命中」。
# 只验证能不能调通看不出效果，看顺序才知道模型是不是真在判断语义。
_RERANK_PROBE: tuple[str, ...] = (
    "QV-100 球阀采用三重密封结构，泄漏率低于国家标准 GB/T 13927",
    "今天天气晴朗，适合户外活动",
)

# 语音测试用的探针文案。选一句短、含数字、不易被模型「纠错改写」的话：
# 测的是通道通不通 + 转写能不能对上，不是识别精度。数字保留是为了让
# 结果里能看出「确实转的是这段音频」而不是别的。
_TTS_PROBE = "语音功能连通性测试，编号一二三。"

router = APIRouter(tags=["cms-ai-admin"])

_READ = Depends(require_permission("cms:ai:read"))
_WRITE = Depends(require_permission("cms:ai:manage"))


# ---------------------------------------------------------------- 内置预设

# 前端「添加服务商」时一键填充。只填 base_url 与推荐模型，
# 密钥永远由用户自己填——把 key 写进代码是任何情况下都不该做的事。
PRESETS: list[dict[str, Any]] = [
    {
        "slug": "openai",
        "name": "OpenAI",
        "kind": "openai",
        "base_url": "https://api.openai.com/v1",
        "models": {
            "chat": "gpt-4o-mini",
            "embedding": "text-embedding-3-small",
            "vision": "gpt-4o-mini",
            "image": "gpt-image-1",
        },
        "note": "能力最全，需外网可达",
    },
    {
        "slug": "dashscope",
        "name": "阿里通义 DashScope",
        "kind": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": {
            "chat": "qwen-plus",
            "embedding": "text-embedding-v3",
            "vision": "qwen-vl-plus",
            "image": "wanx2.1-t2i-turbo",
        },
        "note": "国内直连，chat 与 embedding 都全",
    },
    {
        "slug": "deepseek",
        "name": "DeepSeek",
        "kind": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "models": {"chat": "deepseek-chat"},
        "note": "只有对话，无 embedding / 视觉 / 出图",
    },
    {
        "slug": "moonshot",
        "name": "Moonshot Kimi",
        "kind": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "models": {"chat": "moonshot-v1-8k", "vision": "moonshot-v1-8k-vision-preview"},
        "note": "长文本强，无 embedding",
    },
    {
        "slug": "zhipu",
        "name": "智谱 GLM",
        "kind": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": {
            "chat": "glm-4-flash",
            "embedding": "embedding-3",
            "vision": "glm-4v-flash",
            "image": "cogview-3-flash",
        },
        "note": "全能力覆盖，有免费档",
    },
    {
        "slug": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "kind": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": {
            "chat": "Qwen/Qwen2.5-72B-Instruct",
            "embedding": "BAAI/bge-m3",
            "vision": "Qwen/Qwen2-VL-72B-Instruct",
            "image": "Kwai-Kolors/Kolors",
        },
        "note": "一个 key 覆盖 chat/embedding/视觉/出图，性价比高",
    },
    {
        "slug": "ollama",
        "name": "本地 Ollama",
        "kind": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": {"chat": "qwen2.5:7b", "embedding": "bge-m3", "vision": "llava"},
        "note": "无需密钥，数据不出机器",
    },
    {
        "slug": "teleai",
        "name": "天翼 AI（星辰）",
        "kind": "openai",
        "base_url": "https://api-maas.teleai.com.cn",
        "models": {
            "chat": "Xing4.1-Preview",
            "vision": "TeleAI/TeleMM",
        },
        # chat 走 OpenAI 兼容的 /v1/chat/completions（实测 200）。
        # 注意：视觉调用也走 chat 形状的路径解析（_path 按能力名取 override），
        # 同一服务商两条能力没法各用各的路径 —— 视觉要另建一个服务商，
        # paths.chat 填 /aipaas/mllm/v1/telemm30b/completions。
        "paths": {"chat": "/v1/chat/completions"},
        "note": "chat=Xing4.1-Preview 已带路径；视觉需另建服务商并把"
        "chat 路径改成 /aipaas/mllm/v1/telemm30b/completions；"
        "公网调用另需 X-APP-ID 头（填在 extra_headers）",
    },
]


# ---------------------------------------------------------------- 载荷


class ProviderIn(BaseModel):
    slug: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(default="openai", max_length=32)
    base_url: str = Field(min_length=1, max_length=400)
    # 新建时必填；更新时留空或传掩码串表示「不修改」
    api_key: str = ""
    extra_headers: dict[str, str] | None = None
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    paths: dict[str, str] | None = None
    enabled: bool = True
    remark: str | None = Field(default=None, max_length=255)
    # 站点范围：None=全局（所有站可用），非空=仅该站可见可用（站级隔离）
    site_id: int | None = Field(default=None, description="None=全局；指定站点 id=站内专属")


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    kind: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, max_length=400)
    api_key: str | None = None
    extra_headers: dict[str, str] | None = None
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    paths: dict[str, str] | None = None
    enabled: bool | None = None
    remark: str | None = Field(default=None, max_length=255)
    site_id: int | None = Field(default=None, description="修改站点范围；None=全局")


class CapabilityIn(BaseModel):
    provider_id: int
    model: str = Field(min_length=1, max_length=160)
    params: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


# ---------------------------------------------------------------- 工具


_PATH_KEYS = ("chat", "embedding", "image", "video", "video_query")


def _norm_paths(raw: dict[str, str] | None) -> dict[str, str] | None:
    """规范化路径覆盖：白名单键 + 必须以 / 开头。

    白名单是必要的：拼错的键（如 vison）不会有任何效果，静默存下来只会让人
    以为配置生效了，而请求还打在默认路径上 —— 报出来的错会指向鉴权或模型，
    排查方向完全错。
    """
    if not raw:
        return None
    out: dict[str, str] = {}
    for key, val in raw.items():
        k = (key or "").strip()
        v = (val or "").strip()
        if not v:
            continue
        if k not in _PATH_KEYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"未知的路径键 {k}，可用：{'、'.join(_PATH_KEYS)}",
            )
        if not v.startswith("/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{k} 的路径必须以 / 开头（相对 base_url）",
            )
        out[k] = v
    return out or None


def _norm_base(url: str) -> str:
    text = (url or "").strip().rstrip("/")
    if not text.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="base_url 必须以 http:// 或 https:// 开头",
        )
    # 常见错填：把完整端点点进来了（.../v1/chat/completions）
    for suffix in ("/chat/completions", "/embeddings", "/images/generations"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


async def _provider_out(db: AsyncSession, row: CmsAiProvider) -> dict[str, Any]:
    bound = await db.execute(
        select(CmsAiCapability.capability).where(CmsAiCapability.provider_id == row.id)
    )
    caps = list(bound.scalars().all())
    return {
        "id": row.id,
        "slug": row.slug,
        "name": row.name,
        "kind": row.kind,
        "base_url": row.base_url,
        "api_key_hint": row.api_key_hint or ("****已配置" if row.api_key_enc else ""),
        "has_api_key": bool(row.api_key_enc),
        "extra_headers": row.extra_headers or {},
        "paths": row.paths or {},
        "timeout_seconds": row.timeout_seconds,
        "max_retries": row.max_retries,
        "enabled": row.enabled,
        "remark": row.remark,
        "is_builtin": row.is_builtin,
        "site_id": row.site_id,
        "bound_capabilities": caps,
        "last_test_at": row.last_test_at.isoformat() if row.last_test_at else None,
        "last_test_ok": row.last_test_ok,
        "last_test_error": row.last_test_error,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _make_client(row: CmsAiProvider, model: str, timeout: float | None = None) -> LLMClient:
    key = decrypt_secret(row.api_key_enc)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该服务商的密钥无法解密（SECRET_KEY 可能已变更），请重新填写密钥",
        )
    return LLMClient(
        base_url=row.base_url,
        api_key=key,
        chat_model=model,
        embed_model=model,
        provider=row.kind or "openai",
        timeout=timeout or float(row.timeout_seconds or 60),
        max_retries=0,  # 测试要立刻看到结果，不重试
        extra_headers=dict(row.extra_headers or {}),
        paths=dict(row.paths or {}),
    )


# ---------------------------------------------------------------- 总览


@router.get("/overview", summary="AI 配置总览", dependencies=[_READ])
async def overview(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    reg = await registry.load(db, force=True)
    settings = get_settings()

    provider_count = (
        await db.execute(select(func.count()).select_from(CmsAiProvider))
    ).scalar() or 0
    enabled_count = (
        await db.execute(
            select(func.count()).select_from(CmsAiProvider).where(CmsAiProvider.enabled.is_(True))
        )
    ).scalar() or 0

    caps = []
    for spec in CAPABILITIES:
        ep = reg.endpoint(spec.key)
        caps.append(
            {
                "key": spec.key,
                "label": spec.label,
                "hint": spec.hint,
                "wired": spec.wired,
                "ready": ep is not None,
                "source": ep.source if ep else "none",
                "provider_name": ep.provider_name if ep else "",
                "model": ep.model if ep else "",
            }
        )

    return {
        "ready": any(c["ready"] for c in caps),
        "providers": {"total": provider_count, "enabled": enabled_count},
        "capabilities": caps,
        "env_fallback": {
            "AI_ENABLED": bool(getattr(settings, "AI_ENABLED", False)),
            "has_key": bool(getattr(settings, "AI_API_KEY", "")),
            "note": "后台未配置的能力会自动回退到 .env；后台一旦绑定就以后台为准",
        },
        "registry_error": reg.last_error,
    }


@router.get("/presets", summary="内置服务商预设", dependencies=[_READ])
async def presets() -> list[dict[str, Any]]:
    return PRESETS


# ---------------------------------------------------------------- 服务商


@router.get("/providers", summary="服务商列表", dependencies=[_READ])
async def list_providers(
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    from cenkor_admin.core.site_scope import current_site_id

    sid = current_site_id()
    cond = CmsAiProvider.site_id.is_(None)
    if sid is not None:
        cond = cond | (CmsAiProvider.site_id == sid)
    rows = (
        await db.execute(
            select(CmsAiProvider).where(cond).order_by(CmsAiProvider.id)
        )
    ).scalars().all()
    return [await _provider_out(db, row) for row in rows]


@router.post("/providers", status_code=status.HTTP_201_CREATED, summary="新增服务商")
async def create_provider(
    payload: ProviderIn,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
    _: Any = _WRITE,
) -> dict[str, Any]:
    slug = payload.slug.strip().lower()
    from cenkor_admin.core.site_scope import current_site_id

    # 同站内 slug 唯一；全局与站点各持一份同名也允许（互不干扰）
    sid = payload.site_id if payload.site_id is not None else current_site_id()
    cond = [CmsAiProvider.slug == slug]
    if sid is None:
        cond.append(CmsAiProvider.site_id.is_(None))
    else:
        cond.append(CmsAiProvider.site_id == sid)
    exists = (await db.execute(select(CmsAiProvider.id).where(*cond))).first()
    if exists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"标识 {slug} 在该范围内已存在，请换一个",
        )

    row = CmsAiProvider(
        slug=slug,
        name=payload.name.strip(),
        kind=(payload.kind or "openai").strip(),
        base_url=_norm_base(payload.base_url),
        api_key_enc=encrypt_secret(payload.api_key),
        api_key_hint=secret_hint(payload.api_key),
        extra_headers=payload.extra_headers or None,
        paths=_norm_paths(payload.paths),
        timeout_seconds=payload.timeout_seconds,
        max_retries=payload.max_retries,
        enabled=payload.enabled,
        remark=payload.remark,
        site_id=sid,
        updated_by=user.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await registry.load(db, force=True)
    return await _provider_out(db, row)


@router.patch("/providers/{provider_id}", summary="修改服务商")
async def update_provider(
    provider_id: int,
    payload: ProviderPatch,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
    _: Any = _WRITE,
) -> dict[str, Any]:
    row = await db.get(CmsAiProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="服务商不存在")

    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.kind is not None:
        row.kind = payload.kind.strip() or "openai"
    if payload.base_url is not None:
        row.base_url = _norm_base(payload.base_url)
    if payload.extra_headers is not None:
        row.extra_headers = payload.extra_headers or None
    if payload.paths is not None:
        row.paths = _norm_paths(payload.paths)
    if payload.timeout_seconds is not None:
        row.timeout_seconds = payload.timeout_seconds
    if payload.max_retries is not None:
        row.max_retries = payload.max_retries
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if payload.remark is not None:
        row.remark = payload.remark
    if payload.site_id is not None:
        row.site_id = payload.site_id

    # 密钥：留空或回传掩码串 = 不修改。这个判断必须在前端拿到 hint 之后再存，
    # 否则「编辑其他字段」会顺手把密钥覆盖成 ****a1b2，服务直接不可用。
    if (
        payload.api_key is not None
        and payload.api_key != ""
        and not is_masked_input(payload.api_key)
    ):
        row.api_key_enc = encrypt_secret(payload.api_key)
        row.api_key_hint = secret_hint(payload.api_key)

    row.updated_by = user.id
    await db.commit()
    await db.refresh(row)
    await registry.load(db, force=True)
    return await _provider_out(db, row)


@router.delete("/providers/{provider_id}", summary="删除服务商")
async def delete_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
    _: Any = _WRITE,
) -> dict[str, Any]:
    row = await db.get(CmsAiProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="服务商不存在")

    bound = (
        (
            await db.execute(
                select(CmsAiCapability.capability).where(CmsAiCapability.provider_id == provider_id)
            )
        )
        .scalars()
        .all()
    )
    if bound:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"该服务商仍被这些能力使用：{'、'.join(bound)}。请先解绑或改绑再删除",
        )

    await db.delete(row)
    await db.commit()
    await registry.load(db, force=True)
    return {"ok": True, "deleted": provider_id}


@router.post("/providers/{provider_id}/test", summary="测试服务商连通性")
async def test_provider(
    provider_id: int,
    db: AsyncSession = Depends(get_db),
    _: Any = _WRITE,
) -> dict[str, Any]:
    """两级探测：先拉模型列表（便宜且不消耗 token），失败再发一次最小对话。

    只测「通不通」，不测「模型好不好」——后者交给能力测试。
    """
    row = await db.get(CmsAiProvider, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="服务商不存在")
    if not row.api_key_enc:
        raise HTTPException(status_code=400, detail="该服务商尚未填写密钥")

    ok = False
    detail = ""
    models: list[str] = []
    latency_ms = 0

    key = decrypt_secret(row.api_key_enc)
    if key is None:
        raise HTTPException(status_code=409, detail="密钥无法解密，请重新填写")

    started = time.monotonic()
    # 只有 OpenAI 兼容的通用服务商才保证有 /models。天翼（kind=teleai，走自定义的
    # /aipaas/... 路径）根本没有这个端点，硬打只会拿到 403/404，界面就长期红着
    # 「测试失败」，与密钥对不对无关。这类直接跳到对话探测。
    if (row.kind or "openai") != "openai" or row.paths:
        detail = "该服务商无 /models，直接做对话探测"
    else:
        try:
            headers = {"Authorization": f"Bearer {key}", **dict(row.extra_headers or {})}
            async with httpx.AsyncClient(
                base_url=row.base_url, timeout=httpx.Timeout(15.0, connect=8.0), headers=headers
            ) as http:
                resp = await http.get("/models")
            latency_ms = int((time.monotonic() - started) * 1000)
            if resp.status_code == 200:
                body = resp.json()
                items = body.get("data") if isinstance(body, dict) else None
                if isinstance(items, list):
                    models = [
                        str(it.get("id")) for it in items if isinstance(it, dict) and it.get("id")
                    ][:400]
                ok = True
                detail = f"连接正常，可见 {len(models)} 个模型" if models else "连接正常"
            else:
                detail = f"/models 返回 HTTP {resp.status_code}：{resp.text[:200]}"
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            detail = f"网络不可达：{type(exc).__name__}: {str(exc)[:180]}"

    # /models 不一定实现，退回最小对话探测
    if not ok:
        try:
            client = _make_client(row, model="probe", timeout=20.0)
            # 模型名未知时用该服务商任一能力绑定的模型；都没有就跳过对话探测
            probe_model = ""
            cap_row = (
                (
                    await db.execute(
                        select(CmsAiCapability).where(CmsAiCapability.provider_id == provider_id)
                    )
                )
                .scalars()
                .first()
            )
            if cap_row and cap_row.model:
                probe_model = cap_row.model
            # 只配了轮换路由、没有主绑定的服务商（如天翼当纯备用）也要能探测，
            # 否则这里会因为「未绑定模型」永远判失败，界面上看着像密钥错了。
            if not probe_model:
                # 探测走的是 chat 接口，所以只认 chat/vision 的路由模型：
                # 拿生图/视频模型去发对话，天翼会回 1002「模型不存在」，
                # 反而把「密钥没问题」错判成失败。
                route_rows = (
                    (
                        await db.execute(
                            select(CmsAiRoute)
                            .where(
                                CmsAiRoute.provider_id == provider_id,
                                CmsAiRoute.enabled.is_(True),
                            )
                            .order_by(CmsAiRoute.priority)
                        )
                    )
                    .scalars()
                    .all()
                )
                picked = next(
                    (r for r in route_rows if r.capability in ("chat", "vision") and r.model), None
                )
                if picked is not None:
                    probe_model = picked.model
            if probe_model:
                started = time.monotonic()
                result = await client.chat(
                    [{"role": "user", "content": "ping"}], model=probe_model, max_tokens=4
                )
                latency_ms = int((time.monotonic() - started) * 1000)
                ok = True
                detail = f"对话接口正常（{result.model}）"
            else:
                detail += "；未绑定模型，无法做对话探测"
            await client.aclose()
        except (LLMError, HTTPException) as exc:
            detail += f"；对话探测失败：{str(exc)[:180]}"
        except Exception as exc:  # pragma: no cover
            detail += f"；对话探测异常：{type(exc).__name__}: {str(exc)[:150]}"

    row.last_test_at = datetime.now(UTC)
    row.last_test_ok = ok
    row.last_test_error = None if ok else detail[:1000]
    await db.commit()

    # codeql[py/stack-trace-exposure] -- 服务商连通测试是管理员专属诊断功能（需 admin 权限），
    # detail 为提供商侧错误摘要，刻意返回以便修正 AI 配置，非意外泄露。
    return {"ok": ok, "detail": detail, "latency_ms": latency_ms, "models": models}


# ---------------------------------------------------------------- 轮换路由


class RouteIn(BaseModel):
    capability: str = Field(min_length=1, max_length=32)
    provider_id: int
    model: str = Field(min_length=1, max_length=160)
    params: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=100, ge=0, le=10000)
    weight: int = Field(default=1, ge=1, le=100)
    enabled: bool = True
    site_id: int | None = None


class RoutePatch(BaseModel):
    model: str | None = Field(default=None, max_length=160)
    params: dict[str, Any] | None = None
    priority: int | None = Field(default=None, ge=0, le=10000)
    weight: int | None = Field(default=None, ge=1, le=100)
    enabled: bool | None = None


def _route_out(row: CmsAiRoute, prov: CmsAiProvider | None) -> dict[str, Any]:
    return {
        "id": row.id,
        "capability": row.capability,
        "provider_id": row.provider_id,
        "provider_name": prov.name if prov else "",
        "provider_slug": prov.slug if prov else "",
        "provider_enabled": bool(prov.enabled) if prov else False,
        "model": row.model,
        "params": row.params or {},
        "priority": row.priority,
        "weight": row.weight,
        "enabled": row.enabled,
        "site_id": row.site_id,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/routes", summary="轮换路由列表", dependencies=[_READ])
async def list_routes(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(CmsAiRoute).order_by(CmsAiRoute.capability, CmsAiRoute.priority))).scalars().all()
    provs = (await db.execute(select(CmsAiProvider))).scalars().all()
    by_id = {p.id: p for p in provs}
    return {
        "routes": [_route_out(r, by_id.get(r.provider_id)) for r in rows],
        "providers": [
            {"id": p.id, "slug": p.slug, "name": p.name, "enabled": p.enabled}
            for p in provs
        ],
    }


@router.post("/routes", status_code=status.HTTP_201_CREATED, summary="新增轮换路由")
async def create_route(
    payload: RouteIn,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
    _: Any = _WRITE,
) -> dict[str, Any]:
    if payload.capability not in registry.CAPABILITY_MAP:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"未知能力 {payload.capability}",
        )
    prov = await db.get(CmsAiProvider, payload.provider_id)
    if prov is None:
        raise HTTPException(status_code=404, detail="服务商不存在")

    dup = (
        await db.execute(
            select(CmsAiRoute.id).where(
                CmsAiRoute.capability == payload.capability,
                CmsAiRoute.provider_id == payload.provider_id,
                CmsAiRoute.model == payload.model.strip(),
                CmsAiRoute.site_id.is_(payload.site_id)
                if payload.site_id is None
                else CmsAiRoute.site_id == payload.site_id,
            )
        )
    ).first()
    if dup:
        raise HTTPException(status_code=409, detail="该能力下同一服务商与模型已存在，改优先级即可")

    row = CmsAiRoute(
        capability=payload.capability,
        provider_id=payload.provider_id,
        model=payload.model.strip(),
        params=registry.sanitize_params(payload.capability, payload.params or {}),
        priority=payload.priority,
        weight=payload.weight,
        enabled=payload.enabled,
        site_id=payload.site_id,
        updated_by=user.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await registry.load(db, force=True)
    return _route_out(row, prov)


@router.patch("/routes/{route_id}", summary="修改轮换路由")
async def update_route(
    route_id: int,
    payload: RoutePatch,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
    _: Any = _WRITE,
) -> dict[str, Any]:
    row = await db.get(CmsAiRoute, route_id)
    if row is None:
        raise HTTPException(status_code=404, detail="路由不存在")
    if payload.model is not None:
        row.model = payload.model.strip()
    if payload.params is not None:
        row.params = registry.sanitize_params(row.capability, payload.params)
    if payload.priority is not None:
        row.priority = payload.priority
    if payload.weight is not None:
        row.weight = payload.weight
    if payload.enabled is not None:
        row.enabled = payload.enabled
    row.updated_by = user.id
    await db.commit()
    await db.refresh(row)
    await registry.load(db, force=True)
    return _route_out(row, await db.get(CmsAiProvider, row.provider_id))


@router.delete("/routes/{route_id}", summary="删除轮换路由")
async def delete_route(
    route_id: int,
    db: AsyncSession = Depends(get_db),
    _: Any = _WRITE,
) -> dict[str, Any]:
    row = await db.get(CmsAiRoute, route_id)
    if row is None:
        raise HTTPException(status_code=404, detail="路由不存在")
    await db.delete(row)
    await db.commit()
    await registry.load(db, force=True)
    return {"ok": True, "deleted": route_id}


# ---------------------------------------------------------------- 能力绑定


@router.get("/capabilities", summary="能力绑定总览", dependencies=[_READ])
async def list_capabilities(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    # 返回 {capabilities: [...], providers: [...]} 而不是裸列表：
    # 前端绑定卡片同时需要「可选服务商下拉」。此前注解写成 list[...] 而实际返回
    # dict，FastAPI 拿注解当 response_model 校验，直接 500（响应体校验失败）。
    rows = (await db.execute(select(CmsAiCapability))).scalars().all()
    by_cap = {row.capability: row for row in rows}
    reg = await registry.load(db)

    providers = (await db.execute(select(CmsAiProvider).order_by(CmsAiProvider.id))).scalars().all()

    out: list[dict[str, Any]] = []
    for spec in CAPABILITIES:
        row = by_cap.get(spec.key)
        ep = reg.endpoint(spec.key)
        specs = PARAM_SPECS.get(spec.key, {})
        out.append(
            {
                "key": spec.key,
                "label": spec.label,
                "hint": spec.hint,
                "wired": spec.wired,
                "param_specs": [
                    {
                        "key": pkey,
                        "type": pspec.type,
                        "min": pspec.lo,
                        "max": pspec.hi,
                        "enum": list(pspec.enum),
                    }
                    for pkey, pspec in specs.items()
                ],
                "binding": (
                    {
                        "provider_id": row.provider_id,
                        "model": row.model,
                        "params": row.params or {},
                        "enabled": row.enabled,
                        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                    }
                    if row
                    else None
                ),
                "effective": (
                    {
                        "source": ep.source,
                        "provider_name": ep.provider_name,
                        "model": ep.model,
                        "params": ep.params,
                    }
                    if ep
                    else None
                ),
            }
        )

    return {
        "capabilities": out,
        "providers": [
            {
                "id": p.id,
                "slug": p.slug,
                "name": p.name,
                "enabled": p.enabled,
                "has_api_key": bool(p.api_key_enc),
            }
            for p in providers
        ],
    }


@router.put("/capabilities/{capability}", summary="绑定/更新能力")
async def upsert_capability(
    capability: str,
    payload: CapabilityIn,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
    _: Any = _WRITE,
) -> dict[str, Any]:
    if capability not in registry.CAPABILITY_MAP:
        raise HTTPException(
            status_code=400,
            detail=f"未知能力 {capability}，可选：{'、'.join(registry.CAPABILITY_KEYS)}",
        )
    prov = await db.get(CmsAiProvider, payload.provider_id)
    if prov is None:
        raise HTTPException(status_code=404, detail="服务商不存在")
    if not prov.enabled:
        raise HTTPException(status_code=400, detail="该服务商已停用，请先启用")

    params = sanitize_params(capability, payload.params)
    row = await db.get(CmsAiCapability, capability)
    if row is None:
        row = CmsAiCapability(capability=capability)
        db.add(row)

    row.provider_id = payload.provider_id
    row.model = payload.model.strip()
    row.params = params or None
    row.enabled = payload.enabled
    row.updated_by = user.id

    await db.commit()
    await registry.load(db, force=True)
    await db.refresh(row)
    return {
        "capability": row.capability,
        "provider_id": row.provider_id,
        "model": row.model,
        "params": row.params or {},
        "enabled": row.enabled,
    }


@router.delete("/capabilities/{capability}", summary="解绑能力")
async def delete_capability(
    capability: str,
    db: AsyncSession = Depends(get_db),
    _: Any = _WRITE,
) -> dict[str, Any]:
    row = await db.get(CmsAiCapability, capability)
    if row is None:
        raise HTTPException(status_code=404, detail="该能力未绑定")
    await db.delete(row)
    await db.commit()
    await registry.load(db, force=True)
    return {"ok": True, "capability": capability}


@router.post("/capabilities/{capability}/test", summary="按绑定关系实测能力")
async def test_capability(
    capability: str,
    db: AsyncSession = Depends(get_db),
    _: Any = _WRITE,
) -> dict[str, Any]:
    """按真实调用链测一次。参数从绑定里读，测的就是线上实际会走的路径。"""
    reg = await registry.load(db, force=True)
    ep = reg.endpoint(capability)
    if ep is None:
        raise HTTPException(status_code=400, detail=f"能力「{capability}」尚未绑定可用的服务商")

    spec = registry.CAPABILITY_MAP[capability]
    if not spec.wired:
        return {
            "ok": False,
            "detail": f"{spec.label} 尚未接入调用链，配置已保存但暂不可测",
            "latency_ms": 0,
            "result": None,
        }

    client = LLMClient(
        base_url=ep.base_url,
        api_key=ep.api_key,
        chat_model=ep.model,
        embed_model=ep.model if capability == "embedding" else "",
        provider=ep.kind or "openai",
        timeout=min(ep.timeout, 30.0),
        max_retries=0,
        temperature=float(ep.params.get("temperature", 0.3)),
        extra_headers=ep.extra_headers,
    )

    started = time.monotonic()
    try:
        if capability == "chat":
            # max_tokens 给到 512：当前 chat 是推理模型（MiniMax-M3.1-Flash），
            # 它会先写思考过程再给答案，32 的预算会被思考占满，报
            # 「输出被 max_tokens 截断」—— 看着像服务坏了，其实是预算不够。
            r = await client.chat(
                [{"role": "user", "content": "用两个字回答：收到"}],
                max_tokens=int(ep.params.get("max_tokens", 512)),
            )
            result: Any = {"text": r.text[:200], "model": r.model, "tokens": r.usage.total_tokens}
        elif capability == "embedding":
            vec = await client.embed_one("连通性测试")
            result = {"dim": len(vec), "model": ep.model, "preview": vec[:3]}
        elif capability == "vision":
            # 32x32 纯蓝方块，只验证多模态通道能不能走通。
            # 为什么不是 1x1：火山要求图片最短边 ≥ 14 像素，1x1 会被判
            # InvalidParameter「Image dimensions are too small」——那是参数错，
            # 不是模型不支持，测出来的结论会误导人以为模型没配好。
            pixel = (
                "data:image/png;base64,"
                "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAJ0lEQVR4nO3NsQkAAAgDsJ7u5/"
                "YKByGQPcnsLYFAIBAIBAKBQPAlKPAr/Ez/cO8XAAAAAElFTkSuQmCC"
            )
            r = await client.vision_chat(
                "这张图是什么颜色？只回答颜色。",
                [pixel],
                detail=str(ep.params.get("detail", "low")),
                max_tokens=int(ep.params.get("max_tokens", 512)),
            )
            result = {"text": r.text[:200], "model": r.model}
        elif capability == "image":
            r = await client.generate_image(
                "一个纯红色圆点，白色背景，极简",
                size=ep.params.get("size"),
                quality=ep.params.get("quality"),
                n=1,
            )
            if r.empty:
                raise LLMError("返回里既没有 url 也没有 b64_json")
            result = {
                "urls": r.urls[:2],
                "has_b64": bool(r.b64),
                "model": r.model,
                "revised_prompt": r.revised_prompt[:120],
            }
        elif capability == "video":
            # 视频是**异步任务**：一次生成 60~300 秒，测试接口绝不能等产物。
            # 这里只做两件事——提交任务拿到 id，再查一次状态证明查询通道也通。
            # 提交成功就说明模型 id、密钥、端点、参数全部正确；能不能出片是
            # 服务商排队的事，不是配置问题。
            task = await client.create_video_task(
                "一个红色圆点在白色背景上缓缓放大",
                ratio=str(ep.params.get("ratio") or "16:9"),
                duration=int(ep.params.get("duration") or 5),
                watermark=bool(ep.params.get("watermark", False)),
                resolution=ep.params.get("resolution"),
            )
            if not task.task_id:
                raise LLMError("视频任务提交后没有返回任务 id")
            probe: dict[str, Any] = {"status": task.status, "task_id": task.task_id}
            try:
                snap = await client.query_video_task(task.task_id)
                probe["query_status"] = snap.status
            except Exception as exc:
                # 查询失败不影响「提交成功」这个结论，但要如实带出去
                probe["query_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            result = {
                "task_id": task.task_id,
                "status": task.status,
                "model": task.model,
                "note": "任务已提交（异步生成中，不是失败）",
                **probe,
            }
        elif capability == "rerank":
            # 用一对「该命中 / 不该命中」的样本测：只验证能不能调通看不出效果，
            # 看顺序才知道模型是不是真在判断语义。
            docs = list(_RERANK_PROBE)
            r = await client.rerank("阀门密封性如何", docs, top_n=len(docs))
            if not r.items:
                raise LLMError("返回里没有任何分数")
            result = {
                "order": r.order(),
                "scores": [round(it.score, 4) for it in r.items],
                "model": r.model,
            }
        elif capability == "tts":
            # 合成 → 立刻校验「拿到了非空音频」，不把临时 URL 当结论。
            # 注：speech() 内部已把 OSS 链接下载成 bytes，所以有 byte_size
            # 就证明整条链路（请求 + 产物取回）是通的。
            speech = await client.speech(
                _TTS_PROBE,
                voice=str(ep.params.get("voice") or "longanhuan_v3.6"),
                audio_format=str(ep.params.get("format") or "mp3"),
                sample_rate=int(ep.params.get("sample_rate") or 22050),
            )
            if speech.empty:
                raise LLMError("语音合成返回空音频")
            result = {
                "bytes": len(speech.audio),
                "content_type": speech.content_type,
                "model": speech.model,
                "usage": speech.usage.as_dict(),
            }
        elif capability == "asr":
            # 先 TTS 造一段音频再用 ASR 转写：自给自足，不依赖外部素材，
            # 而且能顺手证明两个方向都通。TTS 不可用时才降级为纯报错。
            from cenkor_admin.core.llm import LLMClient as _Client

            tts_ep = reg.endpoint("tts")
            if tts_ep is None:
                raise LLMError("语音识别自测需要语音合成能力配合，请先绑定 tts")
            tts_client = _Client(
                base_url=tts_ep.base_url,
                api_key=tts_ep.api_key,
                chat_model=tts_ep.model,
                embed_model="",
                provider=tts_ep.kind or "openai",
                timeout=min(tts_ep.timeout, 30.0),
                max_retries=0,
                extra_headers=tts_ep.extra_headers,
            )
            try:
                speech = await tts_client.speech(
                    _TTS_PROBE,
                    voice=str(tts_ep.params.get("voice") or "longanhuan_v3.6"),
                    audio_format=str(tts_ep.params.get("format") or "mp3"),
                )
            finally:
                await tts_client.aclose()
            if speech.empty:
                raise LLMError("自测音频生成失败（TTS 返回空）")
            tr = await client.transcribe(
                speech.audio,
                audio_format=str(ep.params.get("format") or "mp3"),
                language=ep.params.get("language") or "zh",
            )
            result = {
                "text": tr.text[:200],
                "words": len(tr.words),
                "duration": tr.duration,
                "model": tr.model,
                "probe_text": _TTS_PROBE,
            }
        else:  # pragma: no cover - 未来能力
            raise LLMError(f"能力 {capability} 暂无测试实现")
    except Exception as exc:  # 提供商侧什么都可能抛，统一转成可读结果
        await client.aclose()
        logger.warning("cms.ai.capability_test_failed capability={} err={}", capability, str(exc))
        return {
            "ok": False,
            "detail": "连接测试失败，详见服务端日志",
            "latency_ms": int((time.monotonic() - started) * 1000),
            "result": None,
        }

    latency = int((time.monotonic() - started) * 1000)
    await client.aclose()
    return {"ok": True, "detail": "调用成功", "latency_ms": latency, "result": result}
