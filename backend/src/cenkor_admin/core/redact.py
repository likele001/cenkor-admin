"""日志与审计脱敏工具（P0-5）。

统一在「落库 / 写日志」之前剔除密钥、Token 与敏感请求头：

- :func:`redact_headers` 脱敏敏感请求头，其余头原样保留；
- :func:`redact_dict` 递归清洗字典里的敏感键值；
- :func:`redact_text` 掩码文本里的 Bearer / key=value 形态并截断；
- :func:`summarize_params` 把 MCP 调用参数压成摘要：只留键名与短值，
  敏感键打码，复杂结构只留类型，避免把整包参数（可能含凭据）打进日志。

不变量：任何写进 ``audit_logs`` 或结构化日志的内容，都不得出现明文
密钥 / Token / Authorization 头原值。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_MASK = "***"
_MAX_TEXT = 120
_MAX_VALUE = 40

# 敏感请求头（小写匹配）
SENSITIVE_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-mcp-key",
        "x-api-key",
        "api-key",
        "x-secret-token",
        "cookie",
        "set-cookie",
    }
)

# 敏感键名片段（小写包含匹配）
_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "api_key",
    "appsecret",
    "app_secret",
    "access_key",
    "secret_key",
    "authorization",
    "credential",
    "private_key",
)

_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+")
_KEYVAL_RE = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|access_key|secret_key)(\s*[=:]\s*)[^\s,;&]+"
)


def _is_sensitive_key(key: str) -> bool:
    low = str(key).lower()
    return any(part in low for part in _SENSITIVE_KEY_PARTS)


def redact_headers(headers: Any) -> dict[str, str]:
    """脱敏敏感请求头；非敏感头原样保留。"""
    out: dict[str, str] = {}
    if not headers:
        return out
    items: Iterable[tuple[Any, Any]]
    if hasattr(headers, "items"):
        items = headers.items()
    else:
        items = headers
    for k, v in items:
        name = str(k).lower()
        out[str(k)] = _MASK if name in SENSITIVE_HEADER_NAMES else str(v)
    return out


def redact_dict(data: Any) -> Any:
    """递归清洗字典 / 列表里的敏感键值；非容器原样返回。"""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if _is_sensitive_key(k):
                out[k] = _MASK
            elif isinstance(v, dict):
                out[k] = redact_dict(v)
            elif isinstance(v, list):
                out[k] = [redact_dict(i) if isinstance(i, dict) else i for i in v]
            else:
                out[k] = v
        return out
    if isinstance(data, list):
        return [redact_dict(i) if isinstance(i, (dict, list)) else i for i in data]
    return data


def redact_text(text: Any) -> str | None:
    """掩码文本中的凭据形态并截断；None 原样返回。"""
    if text is None:
        return None
    s = str(text)
    s = _BEARER_RE.sub(r"\1" + _MASK, s)
    s = _KEYVAL_RE.sub(r"\1\2" + _MASK, s)
    return s[:_MAX_TEXT]


def summarize_params(params: Any, max_items: int = 8) -> dict[str, Any]:
    """把调用参数压成摘要：敏感键打码，容器只留类型，标量截短。"""
    summary: dict[str, Any] = {}
    if not isinstance(params, dict):
        return {"type": type(params).__name__}

    for i, (k, v) in enumerate(params.items()):
        if i >= max_items:
            summary["_truncated"] = True
            break
        if _is_sensitive_key(k):
            summary[k] = _MASK
        elif isinstance(v, dict):
            summary[k] = "<dict>"
        elif isinstance(v, list):
            summary[k] = f"<list:{len(v)}>"
        elif v is None:
            summary[k] = None
        else:
            sv = str(v)
            summary[k] = sv[:_MAX_VALUE] + ("…" if len(sv) > _MAX_VALUE else "")
    return summary
