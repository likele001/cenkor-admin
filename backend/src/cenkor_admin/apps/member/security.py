"""会员 JWT / Cookie。

与后台、portal 的 token 完全隔离：
- 独立密钥后缀 ``:member``，即使共用 SECRET_KEY 也不会互相冒用；
- payload 带 ``site_id``，跨站点复用 token 一律失效；
- 只放在 HttpOnly + SameSite=Lax 的 cookie 里，页面与 API 共用。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from jose import JWTError, jwt

from cenkor_admin.core.config import get_settings

settings = get_settings()

MEMBER_JWT_ISSUER = "cenkor-member"
MEMBER_COOKIE = "cms_member"
MEMBER_TOKEN_DAYS = 7
_MEMBER_SUFFIX = ":member"


def _member_keys() -> list[str]:
    return [f"{key}{_MEMBER_SUFFIX}" for key in settings.secret_keys]


def create_member_token(
    member_id: int,
    site_id: int,
    *,
    token_version: int = 0,
    expires_days: int | None = None,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(member_id),
        "type": "member",
        "iss": MEMBER_JWT_ISSUER,
        "site_id": site_id,
        "tv": token_version,
        "iat": now,
        "exp": now + timedelta(days=expires_days or MEMBER_TOKEN_DAYS),
    }
    return jwt.encode(payload, _member_keys()[0], algorithm=settings.JWT_ALGORITHM)


def decode_member_token(token: str) -> dict[str, Any]:
    last_err: Exception | None = None
    for key in _member_keys():
        try:
            payload = jwt.decode(token, key, algorithms=[settings.JWT_ALGORITHM])
        except JWTError as exc:
            last_err = exc
            continue
        if payload.get("iss") != MEMBER_JWT_ISSUER or payload.get("type") != "member":
            raise JWTError("不是会员 token")
        return payload
    if last_err:
        raise last_err
    raise JWTError("没有可用的签名密钥")


def read_member_token(request: Request) -> str | None:
    token = request.cookies.get(MEMBER_COOKIE)
    if token:
        return token
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def set_member_cookie(response: Response, token: str, request: Request) -> None:
    response.set_cookie(
        MEMBER_COOKIE,
        token,
        max_age=MEMBER_TOKEN_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def clear_member_cookie(response: Response) -> None:
    response.delete_cookie(MEMBER_COOKIE, path="/")


__all__ = [
    "MEMBER_COOKIE",
    "MEMBER_JWT_ISSUER",
    "JWTError",
    "clear_member_cookie",
    "create_member_token",
    "decode_member_token",
    "read_member_token",
    "set_member_cookie",
]
