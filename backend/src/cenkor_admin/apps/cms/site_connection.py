"""站点 AI 接入连接清单（P0-3）。

职责：为后台生成一份「新 Agent 凭清单 + 环境变量即可连通」的接入清单，
只输出元信息与环境变量名，**绝不写入真实密钥**。

不变量：
1. 清单 / 导出 JSON 中不出现 ``MCP_API_KEY`` 真值，只给 ``token_env`` 变量名；
2. 接入元信息（环境、接入状态、最近连通时间）存 ``Site.settings["ai_connection"]``；
3. 密钥只进运行环境变量，禁止落盘到清单 / 文档 / 仓库。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from cenkor_admin.apps.cms import models

# settings 内保存接入元信息的子键；该子键下也不存密钥。
CONN_KEY = "ai_connection"

ENVIRONMENTS = frozenset({"prod", "staging"})
CONNECTION_STATUSES = frozenset({"pending", "connected", "offline"})

MCP_PATH = "/api/v1/cms/mcp"


def token_env_for(site_key: str) -> str:
    """由站点 key 推导环境变量名（仅变量名，不含值）。

    例：main -> CENKOR_MCP_KEY_MAIN；ai-tool -> CENKOR_MCP_KEY_AI_TOOL。
    """
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", site_key or "").strip("_").upper()
    return f"CENKOR_MCP_KEY_{slug or 'SITE'}"


def base_url_for(domain: str | None) -> str | None:
    """规范化站点域名，返回 ``https://domain``；未绑域名返回 None。"""
    if not domain:
        return None
    d = domain.strip().lower()
    d = re.sub(r"^https?://", "", d).rstrip("/")
    if not d:
        return None
    return f"https://{d}"


def _conn_meta(site: models.Site) -> dict[str, Any]:
    raw = (site.settings or {}).get(CONN_KEY)
    return raw if isinstance(raw, dict) else {}


def connection_item(
    site: models.Site,
    mcp_enabled: bool,
    allow_write: bool,
) -> dict[str, Any]:
    """组装单个站点的接入清单条目（不含任何密钥值）。"""
    conn = _conn_meta(site)
    environment = conn.get("environment")
    environment = environment if environment in ENVIRONMENTS else "prod"

    status = conn.get("connection_status")
    status = status if status in CONNECTION_STATUSES else "pending"

    base = base_url_for(site.domain)
    return {
        "site_id": site.id,
        "key": site.key,
        "name": site.name,
        "kind": site.kind,
        "environment": environment,
        "connection_status": status,
        "token_env": token_env_for(site.key),
        "base_url": base,
        "mcp_endpoint": f"{base}{MCP_PATH}" if base else None,
        "domain": site.domain,
        "has_domain": base is not None,
        "mcp_enabled": mcp_enabled,
        "allow_write": allow_write,
        "last_connected_at": conn.get("last_connected_at"),
    }


def instructions() -> dict[str, Any]:
    """接入向导：遮罩输入密钥的命令与「密钥不落盘」规则。"""
    return {
        "secret_policy": [
            "密钥只存运行环境变量；不要写入聊天、sites.json、Markdown、Git 提交或后台清单。",
            "清单文件只记录环境变量名（token_env），不记录变量值。",
            "MCP 鉴权走 Authorization: Bearer <密钥>（或 X-MCP-Key），密钥不进 URL。",
        ],
        "windows_powershell": [
            "# 当前会话读取，输入不回显：",
            "$env:CENKOR_MCP_KEY_MAIN = Read-Host -AsSecureString",
            "# 长期使用请在系统环境变量中新增同名变量，值不要回显到终端。",
        ],
        "linux_macos": [
            "# 输入时不回显并导出：",
            "read -s CENKOR_MCP_KEY_MAIN && export CENKOR_MCP_KEY_MAIN",
        ],
        "connect_steps": [
            "1. 用 token_env 指定的变量名读取密钥，不要把值写进代码或配置文件。",
            "2. 请求头带 Authorization: Bearer <变量值>（或 X-MCP-Key）。",
            "3. 先发 initialize 握手，再 tools/list 做连通测试。",
            f"4. MCP 入口：{{base_url}}{MCP_PATH}。",
        ],
    }


def build_export_payload(
    sites: Iterable[models.Site],
    mcp_enabled: bool,
    allow_write: bool,
) -> dict[str, Any]:
    """组装清单 / 导出文件的完整结构（仅元信息 + 向导，无密钥）。"""
    return {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "mcp_endpoint_path": MCP_PATH,
        "instructions": instructions(),
        "sites": [connection_item(s, mcp_enabled, allow_write) for s in sites],
    }


def merge_connection(
    site: models.Site,
    environment: str | None,
    connection_status: str | None,
) -> None:
    """把接入元信息合并进 ``site.settings``（不落库，写库由路由提交）。

    校验失败抛 :class:`ValueError`；状态置为 connected 时刷新最近连通时间。
    """
    if environment is not None and environment not in ENVIRONMENTS:
        raise ValueError(f"environment 必须是 {sorted(ENVIRONMENTS)} 之一")
    if connection_status is not None and connection_status not in CONNECTION_STATUSES:
        raise ValueError(f"connection_status 必须是 {sorted(CONNECTION_STATUSES)} 之一")

    settings = dict(site.settings or {})
    conn = dict(settings.get(CONN_KEY) or {})

    if environment is not None:
        conn["environment"] = environment
    if connection_status is not None:
        conn["connection_status"] = connection_status
    if connection_status == "connected":
        conn["last_connected_at"] = datetime.now(UTC).isoformat()

    settings[CONN_KEY] = conn
    site.settings = settings
