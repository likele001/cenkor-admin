"""Cenkor Admin · 审计日志模型 + 中间件"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

import structlog
from fastapi import Request
from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from cenkor_admin.core.compat import json_column
from cenkor_admin.core.db import AsyncSessionLocal, Base
from cenkor_admin.core.redact import redact_text

log = structlog.get_logger()


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        # 月分区（PG 原生 partitioning；MVP 先不分）
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tenant_id: Mapped[int] = mapped_column(Integer, default=1, index=True)
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(500), index=True)
    status_code: Mapped[int] = mapped_column(Integer, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    diff: Mapped[Any] = mapped_column(json_column(), nullable=True)  # 变更前后
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class AuditMiddleware(BaseHTTPMiddleware):
    """记录所有写操作（POST/PATCH/PUT/DELETE）+ 鉴权请求的审计日志。

    安全不变量：审计只落 method/path/status/ip/UA/变更差异/脱敏后的错误，
    **不记录 Authorization、Cookie、X-MCP-Key 等敏感头，也不落请求体**；
    凭据只在内存中解码换 user_id，不进库。
    """

    WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}

    async def dispatch(self, request: Request, call_next):
        # 跳过健康检查 / 文档
        if request.url.path in ("/api/health", "/api/openapi.json") or \
           request.url.path.startswith("/api/docs") or \
           request.url.path.startswith("/api/redoc"):
            return await call_next(request)

        # 写操作或鉴权路径才审计
        should_audit = request.method in self.WRITE_METHODS
        if not should_audit:
            return await call_next(request)

        request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        start = time.time()
        response: Response | None = None
        error: str | None = None
        user_id: int | None = None

        try:
            # 鉴权：尝试从 token 拿 user_id（不强制）
            from jose import JWTError

            from cenkor_admin.core.security import decode_token
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                try:
                    payload = decode_token(auth[7:])
                    if payload.get("type") == "access":
                        user_id = int(payload["sub"])
                except JWTError:
                    pass

            response = await call_next(request)
            # 把 request_id 注入响应头（方便排错）
            response.headers["X-Request-Id"] = request_id
            return response
        except Exception as e:
            # 异常消息可能夹带凭据片段，落库前脱敏并截断
            error = (redact_text(repr(e)) or "")[:500]
            raise
        finally:
            duration_ms = int((time.time() - start) * 1000)
            # 异步写审计（不阻塞响应）
            import asyncio
            asyncio.create_task(
                _write_audit(
                    request_id=request_id,
                    user_id=user_id,
                    method=request.method,
                    path=request.url.path,
                    status_code=response.status_code if response else 500,
                    duration_ms=duration_ms,
                    ip=request.client.host if request.client else None,
                    user_agent=request.headers.get("user-agent", "")[:500],
                    error=error,
                )
            )


async def _write_audit(**kwargs: Any) -> None:
    """异步写审计日志（独立 session）；失败请求同时创建通知。"""
    try:
        async with AsyncSessionLocal() as db:
            db.add(AuditLog(**kwargs))
            await db.commit()

        # 失败请求 → 通知对应用户（仅服务端 5xx 错误才通知；
        # 4xx 是用户在界面已看到的业务报错，不再进铃铛，避免噪声）
        status_code = kwargs.get("status_code", 200)
        user_id = kwargs.get("user_id")
        if status_code >= 500 and user_id:
            from cenkor_admin.apps.notification.service import create_notification
            async with AsyncSessionLocal() as ndb:
                await create_notification(
                    ndb,
                    user_id=user_id,
                    type="audit",
                    title=f"请求失败 ({status_code})",
                    body=f"{kwargs.get('method', '')} {kwargs.get('path', '')} — {kwargs.get('error', '')}",
                    link=None,
                    payload={"request_id": kwargs.get("request_id")},
                )
                await ndb.commit()
    except Exception as e:
        log.warning("audit.write.failed", error=str(e))
