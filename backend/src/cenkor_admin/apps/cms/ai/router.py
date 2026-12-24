"""CMS AI 能力 HTTP 接口

端点分组：
    /ai/content-types/*   对话式建模
    /ai/entries/*         AI 起草 / 翻译 / SEO
    /ai/search            语义检索
    /ai/vectors/rebuild   向量重建
    /ai/usage             AI 用量与成本

鉴权：全部要求登录用户（Depends(get_current_user)）。
AI 未配置时统一返回 503 并给出明确指引，前端据此隐藏 AI 入口。
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import Response, StreamingResponse
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import search_logs
from cenkor_admin.apps.cms.ai import copilot, fact_check, pricing
from cenkor_admin.apps.cms.ai import ingest as ingest_mod
from cenkor_admin.apps.cms.ai.admin_router import router as admin_router
from cenkor_admin.apps.cms.ai.batch_router import router as batch_router
from cenkor_admin.apps.cms.ai.calendar_router import router as calendar_router
from cenkor_admin.apps.cms.ai.content_health import entry_health, site_health
from cenkor_admin.apps.cms.ai.dashboard import router as dashboard_router
from cenkor_admin.apps.cms.ai.embedding import vectorize_entry, vectorize_pending
from cenkor_admin.apps.cms.ai.geo_health_router import router as geo_health_router
from cenkor_admin.apps.cms.ai.health_report import render_html, render_markdown
from cenkor_admin.apps.cms.ai.internal_link import (
    delete_link,
    list_links,
    save_link,
    set_link_status,
    suggest_links,
)
from cenkor_admin.apps.cms.ai.landing_router import router as landing_router
from cenkor_admin.apps.cms.ai.memory_router import router as memory_router
from cenkor_admin.apps.cms.ai.models import CmsAiGeneration, CmsAiPrice
from cenkor_admin.apps.cms.ai.prompt_router import router as prompt_router
from cenkor_admin.apps.cms.ai.redistribute import CHANNELS, channels_meta, redistribute_entry
from cenkor_admin.apps.cms.ai.schema_impact import content_type_impact, field_impact
from cenkor_admin.apps.cms.ai.search import semantic_search, similar_entries
from cenkor_admin.apps.cms.ai.workflow_router import router as workflow_router
from cenkor_admin.apps.cms.knowledge_router import router as knowledge_router
from cenkor_admin.apps.cms.models import ContentType, Entry, SiteConfig
from cenkor_admin.apps.cms.publish_router import router as publish_router
from cenkor_admin.apps.cms.stats_router import router as stats_router
from cenkor_admin.core.db import get_db
from cenkor_admin.core.llm import LLMError, LLMNotConfiguredError, LLMUnsupportedError
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter(prefix="/ai", tags=["cms-ai"])

# 配置管理（服务商 / 能力绑定 / 连通性测试）拆独立模块，
# 本文件只保留「用 AI 干活」的端点，避免一个文件越滚越大。
router.include_router(admin_router)
# 提示词版本化：改一句话不用发版重启
router.include_router(prompt_router)
# 批量生产队列：一次起草 N 篇，逐篇落草稿
router.include_router(batch_router)
# 记忆层：站点记忆（硬事实/软风格）+ 内容记忆（已发布内容索引）
router.include_router(memory_router)
router.include_router(publish_router)
router.include_router(stats_router)
# 排期日历：把已有排期/发布摊到时间轴，只读不写
router.include_router(calendar_router)
# GEO 体检：答案卡覆盖度与完整度盘点，只读不写
router.include_router(geo_health_router)
router.include_router(knowledge_router)
router.include_router(landing_router)
# Agent 工作流编排：拖拽画布定义的流水线，执行引擎在 workflow_engine
router.include_router(workflow_router)
# 驾驶舱放最后：它要在所有能力端点注册完之后才能枚举 registry
router.include_router(dashboard_router)


async def _require_ai(db: AsyncSession) -> None:
    """判定 AI 是否可用，以**实际生效的配置**为准。

    不能用 ``settings.ai_ready`` —— 那只看 ``.env``（AI_ENABLED + AI_API_KEY）。
    后台「AI 设置」里绑好服务商与模型后，registry 里已有可用端点，
    但 .env 仍可能是空的，按 .env 判会把配好的 AI 误报成未启用。
    registry.load 在 TTL 内直接返回缓存，每请求调用零开销。
    """
    from cenkor_admin.apps.cms.ai import registry as ai_registry

    reg = await ai_registry.load(db)
    if reg.endpoint("chat") is None:
        reason = reg.last_error or "未绑定对话服务商"
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"AI 未配置（{reason}）：请在后台「AI 设置」里绑定服务商与模型",
        )

    # 月度成本闸门：超限就不让再发起写操作。读接口（用量/台账）不设限，
    # 否则运营连「钱花到哪了」都看不到。
    # 站级优先：本站 SiteConfig('ai.monthly_cost_limit') 配了就用它，
    # 没配回退全局 settings.AI_MONTHLY_COST_LIMIT_CNY。超限只拦本站，
    # 其他站的 AI 写操作不受影响。
    from cenkor_admin.core.config import get_settings

    sid = current_site_id()
    limit: float | None = None
    if sid is not None:
        cfg = (
            await db.execute(
                select(SiteConfig).where(
                    SiteConfig.site_id == sid,
                    SiteConfig.key == "ai.monthly_cost_limit",
                )
            )
        ).scalar_one_or_none()
        if cfg is not None and cfg.value is not None:
            try:
                limit = float(cfg.value)
            except (TypeError, ValueError):
                limit = None
    if limit is None:
        limit = float(get_settings().AI_MONTHLY_COST_LIMIT_CNY or 0)
    if limit > 0:
        month_start = datetime.now(timezone(timedelta(hours=8))).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        spent_q = select(func.coalesce(func.sum(CmsAiGeneration.cost), 0)).where(
            CmsAiGeneration.created_at >= month_start,
            CmsAiGeneration.status == "ok",
        )
        if sid is not None:
            spent_q = spent_q.where(CmsAiGeneration.site_id == sid)
        spent = (await db.execute(spent_q)).scalar() or 0
        if float(spent) >= limit:
            logger.warning(
                "cms.ai.quota_exceeded site={} spent={} limit={}", sid, spent, limit
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"本月 AI 成本已达上限（¥{float(spent):.2f} / ¥{limit:.2f}），"
                    "已暂停 AI 写操作；请调高上限或下月再用"
                ),
            )


def _map_llm_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LLMNotConfiguredError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, LLMUnsupportedError):
        # 服务商拒绝的是「请求本身」，不是服务故障。给运营看原始 JSON 没用，
        # 要说清是模型不支持还是套餐不含 —— 两者的解法完全不同。
        return HTTPException(status_code=400, detail=_explain_unsupported(str(exc)))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=502, detail=f"AI 服务调用失败：{exc}")


def _explain_unsupported(raw: str) -> str:
    """把服务商的拒绝原因翻译成人能看懂的话。

    服务商返回的是 `{"error":{"code":"UnsupportedModel","message":"..."}}`，
    直接透传给运营等于让他看英文 JSON。这里按 code 归类，给出「去改什么」的
    明确指引 —— 运营看到提示要知道下一步做什么，而不是只知道失败了。
    """
    text = raw or ""
    lowered = text.lower()
    if "unsupportedmodel" in lowered or "does not support" in lowered:
        return (
            "当前绑定的模型不支持这个能力（服务商返回 UnsupportedModel）。"
            "请在后台「AI 设置」里把该能力改绑到服务商支持的模型"
            "（视频生成通常要用 Seedance 系列，且账号套餐需包含视频能力）。"
        )
    if "not support the agent plan" in lowered:
        return (
            "当前服务商套餐不包含该能力。请在后台「AI 设置」里改绑到支持该能力的"
            "服务商，或升级该服务商的套餐。"
        )
    if "authentication" in lowered or ("invalid" in lowered and "key" in lowered):
        return "AI 服务商密钥无效或已失效，请检查后台「AI 设置」里的密钥。"
    if "quota" in lowered or "rate limit" in lowered or "429" in lowered:
        return "AI 服务商配额已用尽或触发限流，请等待配额重置或升级套餐。"
    if "accessdenied" in lowered or "forbidden" in lowered or "403" in lowered:
        return "AI 服务商拒绝了本次调用：没有该模型的权限。请检查账号权限或改绑模型。"
    return f"AI 服务商拒绝了本次调用：{text[:300]}"


# ---------------------------------------------------------------------------
# 对话式建模
# ---------------------------------------------------------------------------
@router.get("/search-terms", response_model=dict[str, Any])
async def list_search_terms(
    days: int = Query(30, ge=1, le=365, description="回看天数"),
    limit: int = Query(30, ge=1, le=200),
    order: str = Query("hits", pattern="^(hits|zero|gap)$", description="hits=搜得最多 / zero=零结果最多 / gap=零结果占比最高"),
    site_id: int = Query(1),
    only_zero: bool = Query(False, description="只看零结果的词"),
    db: AsyncSession = Depends(get_db),
):
    """站内搜索词榜 —— 选题缺口最硬的数据源。

    和 ``/topic-gaps`` 的分工：
    - ``/topic-gaps`` 让模型看「库里已有什么」，判断「还缺什么主题」，是推断；
    - 这里给的是读者**实际打的字**，零结果词就是现成的选题清单，是事实。

    ``result_count`` 是当时命中的公开条目数；零结果词标注出来，
    这些是最该补的内容。
    """
    return {
        "summary": await search_logs.summary(db, days=days, site_id=site_id),
        "items": await search_logs.top_terms(
            db,
            days=days,
            site_id=site_id,
            limit=limit,
            only_zero=only_zero,
            order=order,
        ),
    }


@router.post("/content-types/propose", summary="自然语言生成内容类型草案")
async def propose_content_type(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    description = str(body.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400, detail="缺少 description")

    try:
        spec = await copilot.propose_content_type(
            db,
            description,
            locale=str(body.get("locale") or "zh-CN"),
            created_by=user.id,
            extra_hint=str(body.get("extra_hint") or ""),
        )
        await db.commit()
        return spec
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/content-types/apply", summary="确认并真正创建内容类型")
async def apply_content_type(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    try:
        ct = await copilot.apply_content_type(db, body, created_by=user.id)
        return {
            "id": ct.id,
            "key": ct.key,
            "name": ct.name,
            "created": True,
        }
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


# ---------------------------------------------------------------------------
# 素材直入：附件 → 文本（再交给下面的起草链路）
# ---------------------------------------------------------------------------
_MAX_FILES = 5
_INGEST_TIMEOUT = 180  # 单文件：视频抽帧 + vision 识别最长给 3 分钟


@router.post("/ingest/extract", summary="解析上传素材为文本（PDF/Word/Excel/图片/视频/文本）")
async def ingest_extract(
    files: list[UploadFile] = File(..., description="最多 5 个，单个 ≤ 20MB"),
    note: str = Form(default="", description="用户补充说明，会放在 brief 最前面"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """只做解析，不生成内容。

    前端把返回的 ``brief`` 填进素材框（用户可继续编辑/裁剪），再走
    ``POST /ai/entries/draft/stream``。这样起草链路一行不改，
    素材解析也能单独调试。
    """
    await _require_ai(db)
    if not files:
        raise HTTPException(status_code=400, detail="没有上传文件")
    if len(files) > _MAX_FILES:
        raise HTTPException(status_code=400, detail=f"一次最多 {_MAX_FILES} 个文件")

    started = time.monotonic()
    results: list[ingest_mod.ExtractResult] = []
    failures: list[dict[str, str]] = []

    for f in files:
        name = f.filename or "未命名"
        try:
            data = await f.read()
            r = await asyncio.wait_for(
                ingest_mod.extract_attachment(db, data, name, created_by=user.id),
                timeout=_INGEST_TIMEOUT,
            )
            results.append(r)
            await db.commit()  # 逐个提交，保住已成功文件的识别记账
        except TimeoutError:
            await db.rollback()
            failures.append({"filename": name, "error": f"解析超时（>{_INGEST_TIMEOUT}s）"})
        except Exception as exc:
            await db.rollback()
            failures.append({"filename": name, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
        finally:
            await f.close()

    if not results and failures:
        raise HTTPException(status_code=400, detail=failures[0]["error"])

    brief = ingest_mod.build_brief(results, note)
    return {
        "results": [r.to_dict() for r in results],
        "failures": failures,
        "brief": brief,
        "chars": len(brief),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


# ---------------------------------------------------------------------------
# AI 起草
# ---------------------------------------------------------------------------
@router.post("/entries/draft", summary="根据素材生成条目草稿（不落库）")
async def draft_entry(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    ct_id = body.get("content_type_id")
    brief = str(body.get("brief") or "").strip()
    if not ct_id or not brief:
        raise HTTPException(status_code=400, detail="需要 content_type_id 与 brief")

    try:
        draft = await copilot.draft_entry(
            db,
            int(ct_id),
            brief,
            created_by=user.id,
            lang=str(body.get("lang") or "zh-CN"),
        )
        await db.commit()
        return draft
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/entries/draft/stream", summary="流式起草（SSE：meta/delta/extra/done/error）")
async def draft_entry_stream(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> StreamingResponse:
    """起草流式版：正文 token 边生成边推，告别 45s 白屏。

    SSE 事件序：meta(标题/别名) → delta*(正文) → extra(摘要/字段/SEO) →
    done(完整草稿，与 POST /entries/draft 响应同构) ；失败 error 事件。
    done 里带 _generation_id，前端原样传给 /entries/draft/save 即可保持溯源。
    """
    await _require_ai(db)
    ct_id = body.get("content_type_id")
    brief = str(body.get("brief") or "").strip()
    if not ct_id or not brief:
        raise HTTPException(status_code=400, detail="需要 content_type_id 与 brief")

    async def gen():
        try:
            async for ev, payload in copilot.draft_entry_stream(
                db,
                int(ct_id),
                brief,
                created_by=user.id,
                lang=str(body.get("lang") or "zh-CN"),
            ):
                yield f"event: {ev}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except Exception as exc:
            # copilot 内部已兜底；这里是最后一道防线，绝不让连接静默断掉
            try:
                await db.rollback()
            except Exception:
                pass
            logger.warning("cms.ai.draft_stream_failed err={}", str(exc))
            detail = "AI 服务调用失败，详见服务端日志"
            yield f"event: error\ndata: {json.dumps({'detail': detail}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # nginx 别缓冲 SSE
        },
    )


@router.post("/entries/draft/save", summary="把草稿落库为条目（强制 draft 状态）")
async def save_draft(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    try:
        entry = await copilot.create_entry_from_draft(db, body, created_by=user.id)
        return {"entry_id": entry.id, "status": entry.status, "title": entry.title}
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.get(
    "/entries/{entry_id}/link-suggestions",
    summary="内链建议：找出这篇文章该互链的其它内容",
)
async def entry_link_suggestions(
    entry_id: int,
    max_links: int = Query(default=3, ge=1, le=10),
    candidates: int = Query(default=8, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """内链建议：向量召回候选 + LLM 精选，返回锚文本与插入位置。

    只给建议不自动插入 —— 机器觉得相关不等于读者想点，锚文本也不该由机器定。
    """
    await _require_ai(db)
    entry = await _load_entry(db, entry_id)
    try:
        return await suggest_links(
            db,
            entry,
            created_by=user.id,
            max_links=max_links,
            candidates=candidates,
        )
    except Exception as exc:
        raise _map_llm_error(exc) from exc


@router.post(
    "/entries/{entry_id}/internal-links",
    summary="保存一条内链（待审核）",
)
async def create_internal_link(
    entry_id: int,
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """把一条内链建议落库为 pending（人工或批量建议后调用）。"""
    # 只为校验 entry 存在且属于当前站点（不存在会抛 404），返回值本身用不上
    await _load_entry(db, entry_id)
    try:
        target_id = int(body.get("target_entry_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "target_entry_id 必须为整数")
    anchor = str(body.get("anchor_text") or "").strip()
    if not anchor:
        raise HTTPException(400, "anchor_text 必填")
    if target_id == entry_id:
        raise HTTPException(400, "不能链接到自己")
    link = await save_link(
        db,
        source_entry_id=entry_id,
        target_entry_id=target_id,
        anchor_text=anchor,
        insert_after=body.get("insert_after"),
        created_by=user.id,
    )
    await db.commit()
    return {"id": link.id, "status": link.status}


@router.get(
    "/entries/{entry_id}/internal-links",
    summary="列出某文章的全部内链（含状态）",
)
async def list_internal_links(
    entry_id: int,
    status: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _load_entry(db, entry_id)
    rows = await list_links(db, source_entry_id=entry_id, status=status)

    # 列表要显示目标文章标题：一次批量查回来，避免 N+1
    target_ids = {r.target_entry_id for r in rows}
    meta: dict[int, dict[str, Any]] = {}
    if target_ids:
        trows = (
            await db.execute(
                select(
                    Entry.id,
                    Entry.title,
                    Entry.slug,
                    Entry.status,
                    ContentType.key.label("ct_key"),
                )
                .join(ContentType, ContentType.id == Entry.content_type_id, isouter=True)
                .where(Entry.id.in_(target_ids))
            )
        ).all()
        meta = {
            t.id: {
                "title": t.title,
                "slug": t.slug,
                "status": t.status,
                "ct_key": t.ct_key,
            }
            for t in trows
        }

    # 与 suggest_links 保持一致：已保存的链接也要能一键插进正文
    target_urls: dict[int, str] = {}
    for tid in target_ids:
        m = meta.get(tid) or {}
        if m.get("ct_key"):
            target_urls[tid] = (
                f"/api/v1/public/site/{m['ct_key']}/{m.get('slug') or tid}"
            )
        else:
            target_urls[tid] = f"/api/v1/public/site/entry/{tid}"

    items = [
        {
            "id": r.id,
            "source_entry_id": r.source_entry_id,
            "target_entry_id": r.target_entry_id,
            "target_title": (meta.get(r.target_entry_id) or {}).get("title"),
            "target_slug": (meta.get(r.target_entry_id) or {}).get("slug"),
            "target_status": (meta.get(r.target_entry_id) or {}).get("status"),
            "target_url": target_urls.get(r.target_entry_id),
            "anchor_text": r.anchor_text,
            "insert_after": r.insert_after,
            "status": r.status,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return {"items": items, "total": len(items), "counts": counts}


@router.patch(
    "/internal-links/{link_id}",
    summary="审核内链：approved / rejected / inserted",
)
async def review_internal_link(
    link_id: int,
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    new_status = str(body.get("status") or "").strip()
    if new_status not in ("pending", "approved", "inserted", "rejected"):
        raise HTTPException(400, "status 必须是 pending/approved/inserted/rejected")
    link = await set_link_status(db, link_id, new_status)
    if not link:
        raise HTTPException(404, "内链不存在")
    await db.commit()
    return {"id": link.id, "status": link.status}


@router.delete(
    "/internal-links/{link_id}",
    summary="删除一条内链",
)
async def delete_internal_link(
    link_id: int,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    ok = await delete_link(db, link_id)
    if not ok:
        raise HTTPException(404, "内链不存在")
    await db.commit()
    return {"deleted": True}


@router.get(
    "/schema/field-impact",
    summary="模型变更影响分析：改/删字段前算清会炸多少条已发布内容",
)
async def schema_field_impact(
    content_type_id: int = Query(..., description="内容类型 id"),
    field_key: str = Query(..., description="字段 key"),
    target_field_type: str | None = Query(
        default=None, description="拟改成的目标类型；不传表示「删除该字段」"
    ),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """改字段类型 / 删字段之前，先看清影响面。

    **不调用任何 LLM** —— 纯 SQL 统计 + 类型兼容性判定，所以 AI 未配置也能用。
    兼容性判定复用项目自己的 `validate_field_value`，规则变了这里自动跟着变。
    """
    result = await field_impact(
        db, content_type_id, field_key, target_field_type=target_field_type
    )
    if not result.get("found"):
        raise HTTPException(status_code=404, detail=result.get("reason") or "字段定义不存在")
    return result


@router.get(
    "/schema/content-type-impact",
    summary="模型变更影响分析：整个内容类型的字段影响全景",
)
async def schema_content_type_impact(
    content_type_id: int = Query(..., description="内容类型 id"),
    target_field_type: str | None = Query(default=None, description="拟改成的目标类型"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """逐字段列出影响面 —— 改 schema 前的总览。同样零 LLM 调用。"""
    return await content_type_impact(
        db, content_type_id, target_field_type=target_field_type
    )


@router.get("/health/report", summary="内容健康度体检：全站问题清单")
async def health_report(
    include_drafts: bool = Query(default=False, description="是否把草稿也纳入体检"),
    limit: int = Query(default=100, ge=1, le=500, description="问题条目明细返回条数"),
    stale_days: int = Query(default=365, ge=30, le=3650, description="多少天未更新算陈旧"),
    thin_chars: int = Query(default=300, ge=50, le=5000, description="正文低于多少字算过薄"),
    site_id: int | None = Query(default=None, ge=1, description="显式指定站点（站群报告用）；缺省为当前站"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """十二项体检一次算完，分结构 / SEO / 效果三个维度。

    **零 LLM 调用** —— 纯 SQL + 正则 + 内存分析，AI 未配置也能用。

    分数口径：每条 100 分起扣，站点分 = 各条均值；三个维度各自再有 100 分底的
    维度分（只看一个总分时，效果差会被结构分糊住）。

    扫描全站，`limit` 只影响明细返回条数（否则分数会随分页漂移，
    同一站点两次刷新不一致）。效果维度需要埋点已有数据，否则 `perf_ready=false`。
    """
    if site_id is not None:
        # 站群视角：显式指定站点时 bypass 站点中间件（cms_entries 等是
        # scoped 表，不 bypass 的话查询会被过滤成当前站，永远看不到别的站）。
        from cenkor_admin.core.site_scope import site_scope_bypass

        with site_scope_bypass():
            return await site_health(
                db,
                site_id,
                include_drafts=include_drafts,
                limit=limit,
                stale_days=stale_days,
                thin_chars=thin_chars,
            )
    sid = current_site_id() or 1
    return await site_health(
        db,
        sid,
        include_drafts=include_drafts,
        limit=limit,
        stale_days=stale_days,
        thin_chars=thin_chars,
    )


@router.get("/health/export", summary="内容体检：导出可交付报告（HTML / Markdown）")
async def health_export(
    fmt: str = Query(default="html", alias="format", pattern="^(html|md|markdown)$",
                     description="html 自带样式可直接发客户；md 便于贴进文档"),
    include_drafts: bool = Query(default=False, description="是否把草稿也纳入体检"),
    stale_days: int = Query(default=365, ge=30, le=3650, description="多少天未更新算陈旧"),
    thin_chars: int = Query(default=300, ge=50, le=5000, description="正文低于多少字算过薄"),
    inline: bool = Query(default=False, description="true 时直接在浏览器打开，不下载"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> Response:
    """把体检结果渲染成一份可以直接发出去的报告。

    与 `/health/report` 是**同一套计算**，只换输出形态：
    面板是给自己天天看的（密度高、可点进去），报告是发给客户/老板/外包的
    （口径、阈值、改法都要自己说清楚）。

    明细固定取 500 条 —— 报告不该比面板少东西。
    """
    sid = current_site_id() or 1
    report = await site_health(
        db,
        sid,
        include_drafts=include_drafts,
        limit=500,
        stale_days=stale_days,
        thin_chars=thin_chars,
    )

    rows = (
        await db.execute(
            select(SiteConfig.key, SiteConfig.value).where(SiteConfig.key.like("brand.%"))
        )
    ).all()
    meta = {k: str(v) for k, v in rows if isinstance(v, str)}
    site_name = meta.get("brand.name") or meta.get("brand.name_en") or ""
    site_url = meta.get("brand.domain") or ""

    stamp = datetime.now().strftime("%Y%m%d")
    is_md = fmt in ("md", "markdown")

    if is_md:
        body = render_markdown(report, site_name=site_name)
        media = "text/markdown; charset=utf-8"
        ext = "md"
    else:
        body = render_html(report, site_name=site_name, site_url=site_url)
        media = "text/html; charset=utf-8"
        ext = "html"

    ascii_name = f"content-health-report-{stamp}.{ext}"
    cn_name = quote(f"内容体检报告-{site_name or 'site'}-{stamp}.{ext}")
    disposition = "inline" if inline else "attachment"
    # 中文文件名走 RFC 5987（filename*），老的 filename= 只留 ASCII 兜底
    headers = {
        "Content-Disposition": (
            disposition
            + '; filename="' + ascii_name + '"'
            + "; filename*=UTF-8''" + cn_name
        )
    }
    return Response(content=body, media_type=media, headers=headers)


@router.get("/health/entries/{entry_id}", summary="内容健康度体检：单条明细")
async def health_entry(
    entry_id: int,
    stale_days: int = Query(default=365, ge=30, le=3650),
    thin_chars: int = Query(default=300, ge=50, le=5000),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """单条体检。入度统计取同站点全量已发布条目，避免「局部图谱」误判孤儿。"""
    result = await entry_health(db, entry_id, stale_days=stale_days, thin_chars=thin_chars)
    if result is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    return result


@router.post("/entries/dedup", summary="草稿查重：检测与已有内容是否高度重复")
async def dedup_draft(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """保存/批量起草前调用：给定标题+正文，返回相似命中。

    命中 is_duplicate=True（score >= threshold，默认 0.8）即视为重复，前端据此预警。
    """
    await _require_ai(db)
    title = str(body.get("title") or "").strip()
    content = body.get("content") or {}
    if not title and not content:
        raise HTTPException(status_code=400, detail="需要 title 或 content")
    threshold = float(body.get("threshold") or 0.8)
    try:
        dups = await copilot.detect_duplicates(
            db,
            title,
            content,
            content_type_id=body.get("content_type_id"),
            content_type_key=body.get("content_type_key"),
            threshold=threshold,
            limit=int(body.get("limit") or 5),
        )
    except Exception as exc:
        raise _map_llm_error(exc) from exc
    top = max((d["score"] for d in dups), default=0.0)
    return {
        "duplicates": dups,
        "has_duplicate": any(d["is_duplicate"] for d in dups),
        "top_score": top,
        "threshold": threshold,
    }


@router.post("/entries/{entry_id}/auto-tag", summary="AI 自动打标签（手动补打/重打）")
async def auto_tag_entry(
    entry_id: int,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """给已有条目补打标签：LLM 优先复用标签池，最多新建 3 个；加法式不动已有标签。

    AI 落库的条目会自动打标（后台任务）；这个端点给老条目/人工条目手动用。
    """
    await _require_ai(db)
    entry = await _load_entry(db, entry_id)
    try:
        info = await copilot.auto_tag_entry(db, entry, created_by=user.id)
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc
    return info


# ---------------------------------------------------------------------------
# 翻译 / SEO
# ---------------------------------------------------------------------------
async def _load_entry(db: AsyncSession, entry_id: int) -> Entry:
    entry = (
        await db.execute(select(Entry).where(Entry.id == entry_id, Entry.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if entry is None:
        raise HTTPException(status_code=404, detail=f"条目 {entry_id} 不存在")
    return entry


@router.get("/redistribute/channels", summary="多渠道再分发：支持的渠道与限额")
async def redistribute_channels(
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """渠道清单。纯静态元数据，不需要 AI 配置。"""
    return {"channels": channels_meta()}


@router.post("/entries/{entry_id}/redistribute", summary="多渠道再分发：长文改写成渠道体裁")
async def redistribute(
    entry_id: int,
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """把条目改写成指定渠道体裁，**只返回文本不推送平台**。

    平台发布需要各家的凭据与合规授权，且自动发布有明显封号风险，
    因此这一步只做「改写 + 产出可复制成品」，发布动作留给人。
    """
    channel = str(body.get("channel") or "").strip()
    if channel not in CHANNELS:
        raise HTTPException(
            status_code=400,
            detail=f"channel 无效，可选：{'/'.join(CHANNELS)}",
        )
    await _require_ai(db)
    entry = await _load_entry(db, entry_id)
    try:
        result = await redistribute_entry(
            db,
            entry,
            channel=channel,
            lang=str(body.get("lang") or "zh-CN"),
            created_by=user.id,
        )
        await db.commit()
        return result
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/entries/{entry_id}/translate", summary="AI 翻译条目到多语言")
async def translate_entry(
    entry_id: int,
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    langs = body.get("langs")
    if not isinstance(langs, list) or not langs:
        raise HTTPException(status_code=400, detail='需要 langs 数组，如 ["en-US"]')

    entry = await _load_entry(db, entry_id)
    try:
        result = await copilot.translate_entry(
            db,
            entry,
            [str(lg) for lg in langs],
            created_by=user.id,
            overwrite=bool(body.get("overwrite", False)),
        )
        return {"entry_id": entry_id, "results": result}
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/entries/{entry_id}/seo", summary="生成 SEO 元数据建议")
async def suggest_seo(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    entry = await _load_entry(db, entry_id)
    try:
        result = await copilot.suggest_seo(
            db, entry, created_by=user.id, lang=str(body.get("lang") or "zh-CN")
        )
        await db.commit()
        # 默认只给建议，不覆盖现有 SEO；需要写入时前端再调 entries 更新接口
        return {"entry_id": entry_id, **result}
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/entries/{entry_id}/geo", summary="生成 GEO 答案卡与问答对（不落库）")
async def suggest_geo(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """面向答案引擎的答案卡与问答对。

    与 SEO 拆成两个端点，是因为验收标准不同：SEO 只要不违规，GEO 的答案
    会被 AI 引擎原样引用，必须人工过一眼。所以这里同样只给建议。
    """
    await _require_ai(db)
    entry = await _load_entry(db, entry_id)
    try:
        result = await copilot.suggest_geo(
            db, entry, created_by=user.id, lang=str(body.get("lang") or "zh-CN")
        )
        await db.commit()
        return {"entry_id": entry_id, **result}
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.put("/entries/{entry_id}/geo", summary="保存人工确认后的 GEO 答案卡")
async def save_geo(
    entry_id: int,
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """把确认后的 ``geo`` 合并进 ``entry.seo``，不动 SEO 的其它键。

    整体替换 ``seo`` 会把标题/描述/关键词一起抹掉 —— 那是另一条业务线的
    产物，不能因为保存 GEO 就丢。所以这里只改 ``seo["geo"]`` 这一个键。
    """
    answer = str(body.get("answer") or "").strip()
    if not answer:
        raise HTTPException(status_code=400, detail="答案卡不能为空")

    faq_in = body.get("faq")
    if faq_in is not None and not isinstance(faq_in, list):
        raise HTTPException(status_code=400, detail="faq 必须是数组")

    faq: list[dict[str, str]] = []
    for it in (faq_in or [])[:8]:
        if not isinstance(it, dict):
            continue
        q = str(it.get("q") or "").strip()
        a = str(it.get("a") or "").strip()
        if q and a:
            faq.append({"q": q[:200], "a": a[:1200]})

    entry = await _load_entry(db, entry_id)
    seo = dict(entry.seo or {})
    seo["geo"] = {
        "answer": answer[:600],
        "faq": faq,
        "entities": [
            str(e).strip()[:60]
            for e in (body.get("entities") or [])
            if str(e).strip()
        ][:8],
        "citation_hint": str(body.get("citation_hint") or "").strip()[:300],
    }
    entry.seo = seo
    await db.commit()
    return {"entry_id": entry_id, "geo": seo["geo"]}


# ---------------------------------------------------------------------------
# 事实溯源
# ---------------------------------------------------------------------------
@router.post("/entries/{entry_id}/fact-check", summary="事实核验：标出正文里没有依据的具体说法")
async def fact_check_entry(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """核验一条内容里的事实主张，返回逐句判定与出处。

    刻意**不调 `_require_ai`**：规则层（数字 / 专名与证据比对）完全不依赖模型，
    没配 AI 的站点也该能用它做最基本的事实查漏。模型判定失败时内部降级
    （`degraded=True`），不会像其它 AI 端点那样回 503。

    `materials` 可选：把这篇稿子的原始素材传进来，作为最高优先级的依据
    （比如起草时用的产品参数表、客户给的原始数据）。
    """
    entry = await _load_entry(db, entry_id)
    materials = body.get("materials")
    if materials is not None and not isinstance(materials, list):
        raise HTTPException(status_code=400, detail="materials 必须是字符串数组")

    try:
        result = await fact_check.check_entry(
            db,
            entry,
            materials=[str(m)[:4000] for m in (materials or [])][:5],
            created_by=user.id,
        )
        # 核验本身不写条目，但 _record 会落一条 AI 用量，需要提交
        await db.commit()
        return result
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"事实核验失败：{exc}") from exc


# ---------------------------------------------------------------------------
# 字段级改写（编辑页内嵌）
# ---------------------------------------------------------------------------
@router.post("/text/rewrite", summary="字段级 AI 改写（润色/扩写/精简/标题/摘要）")
async def rewrite_text(
    body: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """改写用户已写下的文字，**不落库**。

    - 单块：`{"text": "...", "action": "polish"}`
    - 多块（HTML 正文由前端拆好）：`{"blocks": ["...", "..."], "action": "polish"}`

    正文之所以走多块，是为了让模型不产出 HTML —— 标签结构由前端 DOM 负责，
    模型只回文本，既不会破坏格式也没有 XSS 面。
    """
    await _require_ai(db)
    action = str(body.get("action") or "polish")
    blocks = body.get("blocks")
    if blocks is not None and not isinstance(blocks, list):
        raise HTTPException(status_code=400, detail="blocks 必须是字符串数组")

    try:
        return await copilot.rewrite_text(
            db,
            action=action,
            text=(str(body.get("text")) if body.get("text") is not None else None),
            blocks=([str(b) for b in blocks] if blocks is not None else None),
            instruction=(str(body.get("instruction")) if body.get("instruction") else None),
            lang=str(body.get("lang") or "zh-CN"),
            context=(str(body.get("context"))[:1000] if body.get("context") else None),
            created_by=user.id,
        )
    except HTTPException:
        raise
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


# ---------------------------------------------------------------------------
# 语义检索
# ---------------------------------------------------------------------------
@router.get("/search", summary="语义 + 关键词混合检索")
async def ai_search(
    q: str = Query(..., min_length=1, description="自然语言查询"),
    content_type_id: int | None = Query(default=None),
    content_type_key: str | None = Query(default=None),
    lang: str = Query(default="base"),
    limit: int = Query(default=10, ge=1, le=50),
    include_drafts: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    try:
        hits = await semantic_search(
            db,
            q,
            content_type_id=content_type_id,
            content_type_key=content_type_key,
            lang=lang,
            limit=limit,
            include_drafts=include_drafts,
        )
        return {"query": q, "count": len(hits), "results": [h.as_dict() for h in hits]}
    except Exception as exc:
        raise _map_llm_error(exc) from exc


@router.get("/entries/{entry_id}/similar", summary="找相似内容")
async def ai_similar(
    entry_id: int,
    lang: str = Query(default="base"),
    limit: int = Query(default=5, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    hits = await similar_entries(db, entry_id, lang=lang, limit=limit)
    return {"entry_id": entry_id, "count": len(hits), "results": [h.as_dict() for h in hits]}


# ---------------------------------------------------------------------------
# 向量维护
# ---------------------------------------------------------------------------
@router.post("/vectors/rebuild", summary="批量补齐/重建条目向量")
async def rebuild_vectors(
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    await _require_ai(db)
    # 补建是逐条调嵌入 API 的长事务：前端超时重试 / 多标签页并发会重复烧钱，
    # 且并发 INSERT 会撞 uq_cms_embedding_target。拿不到锁直接快速返回 busy。
    from sqlalchemy import text as _text

    locked = await db.scalar(_text("SELECT pg_try_advisory_xact_lock(72910421)"))
    if not locked:
        return {"scanned": 0, "processed": 0, "created": 0, "api_calls": 0, "busy": True}

    limit = int(body.get("limit") or 50)
    force = bool(body.get("force", False))
    entry_id = body.get("entry_id")

    try:
        if entry_id:
            entry = await _load_entry(db, int(entry_id))
            calls = await vectorize_entry(db, entry, force=force)
            await db.commit()
            return {"entry_id": int(entry_id), "api_calls": calls}

        result = await vectorize_pending(db, limit=limit)
        return result
    except LLMError as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


# ---------------------------------------------------------------------------
# 用量统计与单价
# ---------------------------------------------------------------------------
@router.get("/usage", summary="AI 调用量、token 消耗与折算金额")
async def ai_usage(
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import registry as ai_registry

    summary = await pricing.usage_summary(db, days=days)
    trend = await pricing.usage_trend(db, days=days)
    prev = await pricing.usage_prev_total(db, days=days)
    reg = await ai_registry.load(db)
    return {
        "days": days,
        "enabled": reg.endpoint("chat") is not None,
        "embed_ready": reg.endpoint("embedding") is not None,
        # 逐日时间序列（缺数据的日子已补零，前端不用再处理空洞）
        "trend": trend,
        # 上一个等长窗口的总量，用于环比。没有它就只是一个孤零零的数字
        "prev": prev,
        **summary,
    }


@router.get("/usage/apps", summary="AI 用量 · 按功能/模型/调用人明细")
async def ai_usage_apps(
    days: int = Query(default=30, ge=1, le=365),
    group_by: str = Query(default="kind"),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """按功能 / 模型 / 调用人三维看调用数 / token / 成本 / 耗时，回答「哪个功能在烧钱」。

    与 /usage 的月聚合不同：这里看最近 days 天，且给出每日趋势，
    便于看某次发布后某个功能用量突然起飞。

    旧版按 params->>'app_key' 分组，但调用方从来没写过 app_key，
    结果 100% 落到 _other —— 分组字段必须是真实有值的维度。
    """
    from datetime import timedelta, timezone

    from sqlalchemy import text as _text

    if group_by not in {"kind", "model", "user", "app"}:
        raise HTTPException(400, "group_by must be kind / model / user / app")

    sid = current_site_id() or 1
    since = datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days)

    if group_by == "kind":
        key_expr = "coalesce(nullif(g.kind, ''), '_other')"
        label_expr = key_expr
        join_sql = ""
    elif group_by == "model":
        # provider 可能为空（旧记录没写），直接拼会出现 /Kwai-Kolors/Kolors 这种前缀斜线
        key_expr = "coalesce(nullif(g.provider || CASE WHEN g.provider <> '' THEN '/' ELSE '' END || g.model, ''), '_other')"
        label_expr = key_expr
        join_sql = ""
    elif group_by == "user":
        key_expr = "coalesce(g.created_by::text, '0')"
        label_expr = "coalesce(nullif(u.nickname, ''), nullif(u.username, ''), '系统/未登录')"
        join_sql = "LEFT JOIN auth_users u ON u.id = g.created_by"
    else:  # app：兼容旧调用；app_key 实际无写入，只会得到 _other
        key_expr = "coalesce(g.params->>'app_key', '_other')"
        label_expr = key_expr
        join_sql = ""

    rows = (
        await db.execute(
            _text(
                f"""
                SELECT {key_expr} AS gkey,
                       {label_expr} AS glabel,
                       count(*) AS calls,
                       coalesce(sum(g.tokens_in), 0) AS tokens_in,
                       coalesce(sum(g.tokens_out), 0) AS tokens_out,
                       coalesce(sum(g.tokens_cache), 0) AS tokens_cache,
                       coalesce(sum(g.cost), 0) AS cost,
                       coalesce(sum(g.latency_ms), 0) AS latency_sum,
                       to_char(g.created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD') AS day
                  FROM cms_ai_generations g
                  {join_sql}
                 WHERE g.site_id = :sid AND g.status = 'ok'
                   AND g.created_at >= :since
                 GROUP BY 1, 2, 9 ORDER BY 1, 9
                """
            ),
            {"sid": sid, "since": since},
        )
    ).all()

    apps: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = r[0]
        a = apps.setdefault(
            key,
            {
                "key": key,
                "label": r[1],
                "app_key": key,  # 兼容旧前端字段
                "calls": 0,
                "tokens": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "tokens_cache": 0,
                "cost": 0.0,
                "latency_sum": 0,
                "avg_latency_ms": 0,
                "trend": {},
            },
        )
        a["calls"] += int(r[2])
        a["tokens_in"] += int(r[3])
        a["tokens_out"] += int(r[4])
        a["tokens_cache"] += int(r[5])
        a["cost"] += float(r[6] or 0)
        a["latency_sum"] += int(r[7] or 0)
        a["tokens"] = a["tokens_in"] + a["tokens_out"]
        a["trend"][r[8]] = int(r[2])

    result: list[dict[str, Any]] = []
    for a in apps.values():
        calls = a["calls"]
        # 旧版用 max(每日均值)：只要某天有一次慢调用，整行延迟就被顶上去。
        # 这里按调用数加权，sum(latency_ms)/count(*) 才是真实平均。
        a["avg_latency_ms"] = int(a["latency_sum"] / calls) if calls else 0
        del a["latency_sum"]
        if group_by == "kind":
            a["drill"] = {"kind": a["key"]}
        elif group_by == "model":
            _, _, model = a["key"].partition("/")
            a["drill"] = {"model": model}
        elif group_by == "user":
            a["drill"] = {"no_user": True} if a["key"] == "0" else {"created_by": int(a["key"])}
        else:
            a["drill"] = None
        result.append(a)

    return {
        "days": days,
        "group_by": group_by,
        "total_apps": len(result),
        "apps": result,
        "rows": result,
    }

# ---------------------------------------------------------------------------
# 调用台账：按人 / 模型 / 类型 / 耗时筛选，回答「这次 AI 调用是谁、用哪个模型、
# 花了多久、成没成」。用量接口只给聚合，出了问题时必须能下钻到单次记录。
# ---------------------------------------------------------------------------
def _gen_out(row: CmsAiGeneration) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "target": row.target,
        "provider": row.provider,
        "model": row.model,
        "prompt_digest": row.prompt_digest,
        "tokens_in": row.tokens_in,
        "tokens_out": row.tokens_out,
        "latency_ms": row.latency_ms,
        "cost": float(row.cost) if row.cost is not None else None,
        "currency": row.currency,
        "status": row.status,
        "error": row.error,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/generations", summary="AI 调用台账（按人/模型/类型/耗时筛选）")
async def ai_generations(
    days: int = Query(default=30, ge=1, le=365),
    created_by: int | None = Query(default=None),
    no_user: bool = Query(default=False),
    model: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    gen_status: str | None = Query(default=None, alias="status"),
    min_latency_ms: int | None = Query(default=None, ge=0),
    max_latency_ms: int | None = Query(default=None, ge=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    since = datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days)
    conds: list[Any] = [CmsAiGeneration.created_at >= since]
    if created_by is not None:
        conds.append(CmsAiGeneration.created_by == created_by)
    if no_user:
        conds.append(CmsAiGeneration.created_by.is_(None))
    if model:
        conds.append(CmsAiGeneration.model == model)
    if kind:
        conds.append(CmsAiGeneration.kind == kind)
    if gen_status:
        conds.append(CmsAiGeneration.status == gen_status)
    if min_latency_ms is not None:
        conds.append(CmsAiGeneration.latency_ms >= min_latency_ms)
    if max_latency_ms is not None:
        conds.append(CmsAiGeneration.latency_ms <= max_latency_ms)

    total = (
        await db.execute(select(func.count()).select_from(CmsAiGeneration).where(*conds))
    ).scalar() or 0
    rows = (
        (
            await db.execute(
                select(CmsAiGeneration)
                .where(*conds)
                .order_by(CmsAiGeneration.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    # 按人 / 按模型的汇总，前端不用再拉全量自己算
    by_user = [
        {"created_by": r[0], "calls": r[1], "cost": float(r[2] or 0)}
        for r in (
            await db.execute(
                select(
                    CmsAiGeneration.created_by,
                    func.count(),
                    func.coalesce(func.sum(CmsAiGeneration.cost), 0),
                )
                .where(*conds)
                .group_by(CmsAiGeneration.created_by)
            )
        ).all()
    ]
    by_model = [
        {"model": r[0] or "", "calls": r[1], "avg_latency_ms": int(r[2] or 0)}
        for r in (
            await db.execute(
                select(
                    CmsAiGeneration.model,
                    func.count(),
                    func.coalesce(func.avg(CmsAiGeneration.latency_ms), 0),
                )
                .where(*conds)
                .group_by(CmsAiGeneration.model)
            )
        ).all()
    ]
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [_gen_out(r) for r in rows],
        "by_user": by_user,
        "by_model": by_model,
    }


def _price_out(row: CmsAiPrice) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider": row.provider or "",
        "model": row.model or "",
        "kind": row.kind or "",
        "unit": row.unit or "token",
        "input_per_m": float(row.input_per_m or 0),
        "output_per_m": float(row.output_per_m or 0),
        # None 与 0 必须分开：None=没配（按输入价计），0=缓存真免费
        "cache_per_m": float(row.cache_per_m) if row.cache_per_m is not None else None,
        "currency": row.currency or "CNY",
        "enabled": bool(row.enabled),
        "note": row.note or "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/prices", summary="AI 单价配置列表")
async def list_prices(
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    rows = (
        (
            await db.execute(
                select(CmsAiPrice).order_by(
                    CmsAiPrice.kind, CmsAiPrice.provider, CmsAiPrice.model, CmsAiPrice.id
                )
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [_price_out(r) for r in rows],
        # 下拉候选用库里真实出现过的业务功能，避免手打错字导致规则永远匹配不上
        "kinds": await pricing.distinct_kinds(db),
        "units": list(pricing.UNITS),
        "note": (
            "单价按每百万 token 计。留空 provider/model/kind 表示任意匹配，精确维度越多越优先。"
            "缓存单价留空 = 按输入价计；填 0 = 缓存免费。"
        ),
    }


@router.put("/prices", summary="新增或更新一条 AI 单价")
async def upsert_price(
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    provider = str(body.get("provider") or "").strip()
    model = str(body.get("model") or "").strip()
    kind = str(body.get("kind") or "").strip()
    if provider == "" and model == "" and kind == "":
        # 全通配规则会把所有调用套上同一个单价，等于「假装算过」
        raise HTTPException(400, "服务商和模型不能都留空，至少指定一个")
    if len(kind) > pricing.MAX_KIND_LEN:
        raise HTTPException(400, f"能力类型过长（≤{pricing.MAX_KIND_LEN} 字符）")
    unit = str(body.get("unit") or "token").strip()
    if unit not in pricing.UNITS:
        raise HTTPException(400, f"计价单位非法：{unit}，可选 {pricing.UNITS}")

    try:
        input_per_m = float(body.get("input_per_m") or 0)
        output_per_m = float(body.get("output_per_m") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "单价必须是数字") from exc
    if input_per_m < 0 or output_per_m < 0:
        raise HTTPException(400, "单价不能为负")
    # 全 0 是合法配置：Kolors / bge-reranker / Agnes 视频这些模型本来免费。
    # 以前拒绝 0 是怕「以为算了其实没算」，现在 cost 快照能区分 NULL（没配价）
    # 和 0（配了价且免费），不必再靠拒绝来防误解。

    # 缓存单价：留空 = 没配（按输入价计），填 0 = 缓存免费
    raw_cache = body.get("cache_per_m")
    cache_per_m: float | None
    if raw_cache is None or (isinstance(raw_cache, str) and raw_cache.strip() == ""):
        cache_per_m = None
    else:
        try:
            cache_per_m = float(raw_cache)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "缓存单价必须是数字") from exc
        if cache_per_m < 0:
            raise HTTPException(400, "缓存单价不能为负")
        if cache_per_m > input_per_m:
            # 缓存比全价还贵，只可能是填错了；放过去会让「缓存节省」变成负数
            raise HTTPException(400, "缓存单价不应高于输入单价，请核对")

    row = (
        await db.execute(
            select(CmsAiPrice).where(
                CmsAiPrice.provider == provider,
                CmsAiPrice.model == model,
                CmsAiPrice.kind == kind,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = CmsAiPrice(provider=provider, model=model, kind=kind)
        db.add(row)

    row.unit = unit
    row.input_per_m = input_per_m
    # 按张计价没有「输出」的概念，强制归零，避免页面显示一个永远不参与计算的数
    row.output_per_m = 0 if unit == "image" else output_per_m
    # 按张/按条计价同样没有缓存概念
    row.cache_per_m = cache_per_m if unit == "token" else None
    row.currency = str(body.get("currency") or "CNY").strip()[:8] or "CNY"
    row.enabled = bool(body.get("enabled", True))
    row.note = str(body.get("note") or "").strip()[:200]
    await db.commit()
    await db.refresh(row)
    # 价格表有进程内缓存（60s），改完立刻失效 —— 否则运营改完价要等一分钟才生效，
    # 中途的调用还会按旧价记快照
    pricing.invalidate_cache()
    return {"ok": True, "price": _price_out(row)}


@router.post("/prices/recalc", summary="按当前单价重算历史成本快照")
async def recalc_price_snapshots(
    days: int | None = Query(default=None, ge=1, le=3650),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """把历史记录的 `cost` 用当前单价重算一遍。

    专门为「单价一开始填错了」准备。日常不需要动 —— 正常调价不该追溯历史，
    否则上个月的账单这个月会变，对账没法做。所以这是个显式动作，不自动跑。
    """
    return {"ok": True, **await pricing.recalc_costs(db, days=days)}


@router.delete("/prices/{pid}", summary="删除一条 AI 单价")
async def delete_price(
    pid: int,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    row = await db.get(CmsAiPrice, pid)
    if row is None:
        raise HTTPException(404, "单价规则不存在")
    await db.delete(row)
    await db.commit()
    pricing.invalidate_cache()
    return {"ok": True, "deleted": pid}


# ---------------------------------------------------------------------------
# 问答式站内搜索
# ---------------------------------------------------------------------------
@router.post("/ask", summary="问答式检索：带引用的作答（后台自查用）")
async def ai_ask(
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """与公开端点 `/public/ask` 同一套逻辑。

    后台单独留一个口子，是因为运营需要**在发布前**确认「访客这么问，我们能答上来吗」——
    对外端只看得到已发布内容，这个口子可以带上草稿自测。
    """
    from cenkor_admin.apps.cms.ai import qa_search

    question = str(body.get("question") or body.get("q") or "").strip()
    if not question:
        raise HTTPException(400, "question 不能为空")
    if len(question) > 500:
        raise HTTPException(400, "问题过长（上限 500 字）")

    ct_id = body.get("content_type_id")
    ct_key = (str(body.get("content_type_key")) if body.get("content_type_key") else None)
    top_k = int(body.get("top_k") or 5)
    if ct_key and not ct_id:
        from cenkor_admin.apps.cms.models import ContentType

        ct_id = (
            await db.execute(select(ContentType.id).where(ContentType.key == ct_key))
        ).scalar()
        if ct_id is None:
            raise HTTPException(404, f"内容类型不存在: {ct_key}")

    try:
        return await qa_search.ask(
            db,
            question,
            content_type_id=int(ct_id) if ct_id else None,
            top_k=max(1, min(top_k, 20)),
            created_by=user.id,
        )
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


# ---------------------------------------------------------------------------
# 选题 Gap 分析
# ---------------------------------------------------------------------------
@router.get("/topic-gaps", summary="选题缺口分析：已有 vs 该有")
async def ai_topic_gaps(
    content_type_key: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import topic_gap

    await _require_ai(db)
    if content_type_key:
        from cenkor_admin.apps.cms.models import ContentType

        exists = (
            await db.execute(select(ContentType.id).where(ContentType.key == content_type_key))
        ).scalar()
        if exists is None:
            raise HTTPException(404, f"内容类型不存在: {content_type_key}")
    try:
        result = await topic_gap.analyze(
            db, content_type_key=content_type_key, limit=limit, created_by=user.id
        )
        # 效果回填：给每个缺口附上同类主题的历史表现。
        # 放在 AI 调用之后而不是塞进提示词 —— 数据作为证据给人看，
        # 不要让它变成模型编造因果的素材。注入失败只丢证据，不影响选题结果。
        try:
            from cenkor_admin.apps.cms import stats as cms_stats

            result = await cms_stats.enrich_topic_gaps(db, result)
        except Exception as exc:
            logger.warning("cms.topic.evidence_failed err={}", str(exc))
        return result
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


# ---------------------------------------------------------------------------
# 抽样质检与模型 A/B
# ---------------------------------------------------------------------------
@router.get("/quality/samples", summary="随机抽 AI 产出，供人打分")
async def ai_quality_samples(
    size: int = Query(default=5, ge=1, le=20),
    days: int = Query(default=90, ge=1, le=3650),
    content_type_id: int | None = Query(default=None),
    include_reviewed: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    return await quality.sample_entries(
        db,
        size=size,
        days=days,
        content_type_id=content_type_id,
        include_reviewed=include_reviewed,
        site_id=current_site_id(),
    )


@router.post("/quality/reviews", summary="提交一条质检打分")
async def ai_quality_review(
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality
    from cenkor_admin.apps.cms.models import Entry

    entry_id = body.get("entry_id")
    if not entry_id:
        raise HTTPException(400, "entry_id 不能为空")
    # 先查一次再打分：条目不存在是 404，不是「参数错了」（400 会让人去查请求体）
    if await db.get(Entry, int(entry_id)) is None:
        raise HTTPException(404, f"条目不存在：{entry_id}")

    try:
        return await quality.submit_review(
            db,
            entry_id=int(entry_id),
            scores=body.get("scores") or {},
            verdict=str(body.get("verdict") or "pass"),
            note=str(body.get("note") or ""),
            reviewer_id=user.id,
            site_id=current_site_id(),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/quality/stats", summary="质量曲线 / 模型对比 / 覆盖率")
async def ai_quality_stats(
    weeks: int = Query(default=12, ge=1, le=52),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    return await quality.stats(db, weeks=weeks, site_id=current_site_id())


@router.post("/quality/ab", summary="模型 A/B：同题两版，盲评前不揭晓模型名")
async def ai_quality_ab_run(
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    await _require_ai(db)
    try:
        return await quality.run_ab(
            db,
            topic=str(body.get("topic") or ""),
            model_a=str(body.get("model_a") or ""),
            model_b=str(body.get("model_b") or ""),
            max_tokens=int(body.get("max_tokens") or 3000),
            created_by=user.id,
            site_id=current_site_id(),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/quality/ab/{run_id}/review", summary="提交 A/B 盲评结论并揭晓模型")
async def ai_quality_ab_review(
    run_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    try:
        return await quality.review_ab(
            db,
            run_id=run_id,
            winner=str(body.get("winner") or ""),
            note=str(body.get("note") or ""),
            reviewer_id=user.id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/quality/ab", summary="A/B 历史（未评的保持盲态）")
async def ai_quality_ab_list(
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    return await quality.list_ab_runs(db, limit=limit, site_id=current_site_id())


@router.get("/quality/ab/{run_id}", summary="单条 A/B 详情（未评时不含模型名）")
async def ai_quality_ab_detail(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    try:
        return await quality.get_ab_run(db, run_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


# ---------------------------------------------------------------------------
# AI 配图
# ---------------------------------------------------------------------------
@router.get("/illustration/options", summary="配图可选的比例与风格")
async def ai_illustration_options(
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import illustration

    return illustration.options_meta()


@router.post("/entries/{entry_id}/illustration", summary="按正文语义生成配图并落媒体库")
async def ai_entry_illustration(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import illustration

    entry = await db.get(Entry, entry_id)
    if entry is None or entry.deleted_at is not None:
        raise HTTPException(404, f"条目不存在：{entry_id}")

    try:
        return await illustration.generate_for_entry(
            db,
            entry,
            hint=str(body.get("hint") or ""),
            style=str(body.get("style") or "photo"),
            aspect=str(body.get("aspect") or "wide"),
            apply=str(body.get("apply") or "none"),
            created_by=user.id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.post("/media/{media_id}/attach", summary="把已有媒体挂到条目（og_image / 正文首图）")
async def ai_media_attach(
    media_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import illustration
    from cenkor_admin.apps.cms.models import Media

    entry_id = body.get("entry_id")
    if not entry_id:
        raise HTTPException(400, "entry_id 不能为空")
    entry = await db.get(Entry, int(entry_id))
    if entry is None or entry.deleted_at is not None:
        raise HTTPException(404, f"条目不存在：{entry_id}")
    media = await db.get(Media, media_id)
    if media is None:
        raise HTTPException(404, f"媒体不存在：{media_id}")

    try:
        applied = await illustration.attach_media(
            db, entry, media, mode=str(body.get("mode") or "og_image")
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"entry_id": entry.id, "media_id": media.id, "applied": applied, "url": media.url}


# ---------------------------------------------------------------------------
# AI 视频
# ---------------------------------------------------------------------------
@router.get("/video/options", summary="视频可选的比例、时长与模式")
async def ai_video_options(
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import video

    return video.options_meta()


@router.post("/entries/{entry_id}/video", summary="提交视频生成任务（异步，立刻返回任务号）")
async def ai_entry_video(
    entry_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """提交后立刻返回，不等产物。

    真等 5 分钟的话，nginx `proxy_read_timeout` 60 秒就把连接掐了，
    用户看到的是 504 而不是「生成中」。所以这里只负责提交，进度靠轮询。
    """
    from cenkor_admin.apps.cms.ai import video

    entry = await db.get(Entry, entry_id)
    if entry is None or entry.deleted_at is not None:
        raise HTTPException(404, f"条目不存在：{entry_id}")

    try:
        job = await video.submit(
            db,
            entry,
            mode=str(body.get("mode") or "t2v"),
            source_media_id=body.get("source_media_id"),
            ratio=str(body.get("ratio") or "16:9"),
            duration=int(body.get("duration") or 5),
            hint=str(body.get("hint") or ""),
            prompt=str(body.get("prompt") or ""),
            created_by=user.id,
        )
        return await video.job_to_dict(db, job)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        raise _map_llm_error(exc) from exc


@router.get("/video/jobs/{job_id}", summary="查询视频任务进度（顺便推进一次状态）")
async def ai_video_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import video
    from cenkor_admin.apps.cms.ai.models import CmsAiVideoJob

    job = await db.get(CmsAiVideoJob, job_id)
    if job is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
    # 后台协程丢了（进程重启）时，这里能把状态追回来
    job = await video.refresh(db, job)
    return await video.job_to_dict(db, job)


@router.get("/video/jobs", summary="视频任务列表（按条目或全局）")
async def ai_video_jobs(
    entry_id: int | None = None,
    limit: int = 10,
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import video

    jobs = await video.list_jobs(db, entry_id=entry_id, limit=limit)
    return {"items": [await video.job_to_dict(db, j) for j in jobs]}


@router.post("/video/jobs/{job_id}/attach", summary="把已完成的视频挂到条目")
async def ai_video_attach(
    job_id: int,
    body: dict[str, Any] = Body(default={}),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import video
    from cenkor_admin.apps.cms.ai.models import CmsAiVideoJob

    job = await db.get(CmsAiVideoJob, job_id)
    if job is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
    job = await video.refresh(db, job)
    entry_id = body.get("entry_id") or job.entry_id
    if not entry_id:
        raise HTTPException(400, "entry_id 不能为空")
    entry = await db.get(Entry, int(entry_id))
    if entry is None or entry.deleted_at is not None:
        raise HTTPException(404, f"条目不存在：{entry_id}")
    try:
        applied = await video.attach_video(
            db, entry, job, mode=str(body.get("mode") or "body_head")
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "entry_id": entry.id,
        "job_id": job.id,
        "applied": applied,
        "cover_url": (await video.job_to_dict(db, job)).get("cover_url"),
    }


@router.get("/quality/models", summary="A/B 候选模型（来自当前对话服务商）")
async def ai_quality_models(
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    from cenkor_admin.apps.cms.ai import quality

    await _require_ai(db)
    return await quality.list_models(db)
