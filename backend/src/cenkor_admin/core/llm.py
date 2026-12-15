"""OpenAI 兼容 LLM 客户端。

设计目标：
- **零新增依赖**：只用项目已装的 httpx，不引 openai SDK，便于离线交付与打包瘦身
- **多 provider**：只要能说 OpenAI 协议就能接（OpenAI / DeepSeek / 通义 / Moonshot / 智谱 / vLLM / Ollama）
- **可降级**：未配置密钥时抛 LLMNotConfiguredError，调用方自行回退到人工流程，绝不阻塞主链路
- **可观测**：每次调用返回 token 用量与耗时，供 cms_ai_generations 表做溯源与成本核算

对外 API：
    llm = get_llm()
    r = await llm.chat([{"role": "user", "content": "..."}])
    data = await llm.chat_json(messages, hint="...")      # 强制 JSON 并容错解析
    vecs = await llm.embed(["文本1", "文本2"])
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import mimetypes
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from cenkor_admin.core.config import get_settings


class LLMError(RuntimeError):
    """LLM 调用失败（网络、鉴权、限流重试耗尽、响应不可解析）"""


class LLMNotConfiguredError(LLMError):
    """未配置 AI_API_KEY 等必要参数——调用方应降级而非报错给用户"""


class LLMUnsupportedError(LLMError):
    """服务商拒绝了请求本身（模型不支持、套餐不含该能力、参数非法）。

    为什么单独一类：这类错误重试一万次也是同样结果 —— 换模型或换套餐才行。
    上层看到它就知道「这是配置问题，去后台改绑定/充值」，而不是「服务抖动，
    稍后重试」。返回给运营的文案也完全不同：给一句「AI 服务调用失败：
    HTTP 404: {一大段 JSON}」等于没说话。
    """


class LLMTransientError(LLMError):
    """上游暂时不可用：限流 429、5xx、超时、连接被断。

    与 LLMUnsupportedError 正好相反的那一半：那个换服务商也没用（模型不存在、
    参数非法），这个换一家可能就好了。轮换只认这一种，其余一律直接抛 ——
    把 401 也当成可轮换，会把「密钥填错了」变成「试了三个上游都失败」。
    """


class LLMTaskTimeoutError(LLMError):
    """异步任务（生图 / 视频）**已提交成功**，但结果没在期限内产出。

    刻意不继承 LLMTransientError：这类任务的计费发生在「提交成功」那一刻，
    轮询超时只说明生成慢或丢单，钱已经花了。如果把它当可重试错误抛出去，
    轮换链会换一家重新提交 —— 同一条内容被计费两次。
    上层只应告警 + 保留任务号，由人工判断要不要重来。
    """


@dataclass(slots=True)
class LLMUsage:
    tokens_in: int = 0
    tokens_out: int = 0
    total_tokens: int = 0
    # 输入中命中 prompt cache 的部分，**已包含在 tokens_in 里**（各家的
    # prompt_tokens 都是含缓存的总数）。单独记一份是为了按缓存价打折 ——
    # 缓存价通常只有正常输入价的 1/10，混在一起算会系统性高估成本。
    tokens_cache: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "total_tokens": self.total_tokens,
            "tokens_cache": self.tokens_cache,
        }


def extract_cache_tokens(usage: dict[str, Any] | None) -> int:
    """从各家 usage 里挖出「命中缓存的输入 token 数」。

    各服务商字段名完全不统一，且都是可选的 —— 拿不到就返回 0（表示
    「不知道」，此时按全价计费，绝不假设得了便宜）：

    - OpenAI / 火山方舟 / 硅基流动：`prompt_tokens_details.cached_tokens`
    - DeepSeek：`prompt_cache_hit_tokens`
    - Anthropic 原生：`cache_read_input_tokens`
    - 少数网关把 `cached_tokens` 平铺在 usage 顶层
    """
    if not isinstance(usage, dict):
        return 0

    def _int(v: Any) -> int:
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            return 0

    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        hit = _int(details.get("cached_tokens"))
        if hit:
            return hit

    for key in ("prompt_cache_hit_tokens", "cache_read_input_tokens", "cached_tokens"):
        hit = _int(usage.get(key))
        if hit:
            return hit
    return 0


@dataclass(slots=True)
class LLMResult:
    """一次补全的结果 + 可观测元数据"""

    text: str
    model: str
    provider: str
    usage: LLMUsage = field(default_factory=LLMUsage)
    latency_ms: int = 0
    finish_reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def meta(self) -> dict[str, Any]:
        """落库用的溯源信息（不含正文，避免日志膨胀）"""
        return {
            "provider": self.provider,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "finish_reason": self.finish_reason,
            **self.usage.as_dict(),
        }


# --------------------------------------------------------------------------
# JSON 抽取：模型偶尔会在 JSON 外包 ```json 或加前言，这里做容错
# --------------------------------------------------------------------------
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> Any:
    """从模型输出里尽力抽出一个 JSON 值。

    依次尝试：整段解析 → 去代码围栏 → 定位首个 { 或 [ 到最后一个闭合符。
    全部失败抛 LLMError，调用方据此重试或降级。
    """
    if not text or not text.strip():
        raise LLMError("模型返回空响应")

    candidates: list[str] = [text.strip()]

    # 抽取 ```json ... ``` 块
    for m in _FENCE_RE.findall(text):
        candidates.append(m.strip())

    # 定位平衡括号区间（优先对象，其次数组）
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])

    for cand in candidates:
        if not cand:
            continue
        try:
            return json.loads(cand)
        except (ValueError, TypeError):
            continue

    preview = text[:200].replace("\n", " ")
    raise LLMError(f"无法从模型输出解析 JSON（前 200 字符：{preview}）")


# ---------------------------------------------------------------- 出口节流

# 默认 UA 别用 httpx 自带的 `python-httpx/x.y`：天翼这类带前置风控的网关会
# 直接把「脚本指纹 + 高频」判成扫描，回 403 控制台 HTML，连正常接口一起封。
_DEFAULT_UA = "cenkor-cms/0.8.5 (api-client; +https://cenkor.cn)"

# 上游最小请求间隔（秒）。天翼正规配额只有 1 QPS，连发必然超 —— 超了不是
# 限速回 429，而是整台机器被风控封十几分钟。用一个全局排队把瞬间并发摊平成
# 稳定速率：排队成本几百毫秒，被封的成本是服务不可用。
_UPSTREAM_MIN_INTERVAL: dict[str, float] = {"teleai": 1.05}
_throttle_lock = asyncio.Lock()
_throttle_next_at: dict[str, float] = {}


async def _throttle_upstream(key: str, min_interval: float) -> None:
    """按 key（服务商+域名）排队，保证两次请求间隔不少于 min_interval。"""
    if min_interval <= 0 or not key:
        return
    loop = asyncio.get_running_loop()
    async with _throttle_lock:
        now = loop.time()
        ready_at = max(now, _throttle_next_at.get(key, 0.0))
        _throttle_next_at[key] = ready_at + min_interval
    if ready_at > now:
        await asyncio.sleep(ready_at - now)


def _is_gateway_block(resp: Any) -> bool:
    """403 且回 HTML —— 前置网关/WAF 的 IP 风控，不是权限错。

    判据必须同时满足两个条件：真正的权限失败（无此算法、密钥错）都是 403/401
    + JSON 业务码；只有风控拦人时才吐前端页面外壳。把两者混为一谈，轮换会把
    「配置错了」当「换家能好」，或者把「换个出口就好」当「彻底不可用」。
    """
    if getattr(resp, "status_code", 0) != 403:
        return False
    head = (resp.text or "")[:200].lstrip().lower()
    return head.startswith("<")


class LLMClient:
    """OpenAI 兼容协议的轻量异步客户端。

    生命周期：应用启动时首次 get_llm() 创建，进程内复用 httpx 连接池。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        chat_model: str,
        embed_model: str,
        provider: str = "openai",
        timeout: float = 60.0,
        max_retries: int = 2,
        temperature: float = 0.3,
        embed_base_url: str = "",
        embed_api_key: str = "",
        extra_headers: dict[str, str] | None = None,
        paths: dict[str, str] | None = None,
        embed_params: dict[str, Any] | None = None,
        vision_params: dict[str, Any] | None = None,
        chat_params: dict[str, Any] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.chat_model = chat_model
        self.embed_model = embed_model
        self.provider = provider
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.temperature = temperature

        # embedding 可以走另一家服务商（常见：chat 用 DeepSeek 省钱，embedding 用通义）。
        # 留空则回退主配置——单服务商的用户完全感知不到这个参数的存在。
        # 网关常要求额外鉴权头（如 X-Api-Version / api-key），一并带上
        self.extra_headers = {k: str(v) for k, v in (extra_headers or {}).items() if k and v}
        # 路径覆盖：键为 chat / embedding / image / video / video_query。
        # 不是所有厂商都守 OpenAI 的路径约定（天翼视觉在 /aipaas/... 下，
        # 生图是异步提交而非 /images/generations），用服务商级覆盖表达，
        # 缺省仍走内置默认，老配置零改动。
        self.paths = {str(k): str(v) for k, v in (paths or {}).items() if k and v}

        # embedding 厂商私有参数（如豆包 dimensions=1024 降维）。
        # 只有非 None 的键才透传，避免 None 把厂商默认值冲掉。
        self.embed_params: dict[str, Any] = {
            k: v for k, v in (embed_params or {}).items() if v is not None
        }
        # 视觉侧只有少数厂商私有字段：目前是 thinking（天翼默认开思考）
        self.vision_params: dict[str, Any] = {
            k: v for k, v in (vision_params or {}).items() if v is not None
        }
        # chat 侧同理：天翼 Xing4.1-Preview 的深度思考开关
        self.chat_params: dict[str, Any] = {
            k: v for k, v in (chat_params or {}).items() if v is not None
        }

        self.embed_base_url = (embed_base_url or base_url).rstrip("/")
        self._embed_api_key = embed_api_key or api_key
        self._embed_is_separate = bool(
            embed_base_url and embed_base_url.rstrip("/") != self.base_url
        )

        self._client: httpx.AsyncClient | None = None
        self._embed_client: httpx.AsyncClient | None = None
        # 原生（非 OpenAI 兼容）端点连接池：token-plan 的 TTS/ASR 走
        # /api/v1/services/... 而非 /compatible-mode/v1/...，base_url 不同，
        # 必须独立建池，不能复用 chat 的 client。
        self._native_client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        # embedding 维度缓存：不同模型维度不同，首次调用后记录
        self.detected_dim: int | None = None
        # 最近一次 embed 的用量：embedding 接口也按 token 计费，
        # 调用方（向量化 / 用量记账）需要它才能把这块成本算进去。
        # 单实例共享，并发时会互相覆盖 —— 只影响记账精度，不影响功能。
        self.last_embed_usage: dict[str, int] = {}

    # ---------------- 基础设施 ----------------

    @property
    def configured(self) -> bool:
        return bool(self._api_key and self.base_url)

    @property
    def embed_configured(self) -> bool:
        """语义检索是否可用（需要 embed 模型名 + 对应密钥）"""
        return bool(self.embed_model and self._embed_api_key and self.embed_base_url)

    def _build_client(self, base_url: str, api_key: str) -> httpx.AsyncClient:
        headers: dict[str, str] = dict(self.extra_headers.items())
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(self.timeout, connect=15.0),
            headers={
                # UA/Accept 放最前面，允许服务商级 extra_headers 覆盖
                "User-Agent": _DEFAULT_UA,
                "Accept": "application/json",
                **headers,
                "Content-Type": "application/json",
            },
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )

    async def _queue_slot(self) -> None:
        """发请求前排队，避免瞬时并发触发上游风控（当前只有天翼有间隔）。"""
        prop = (self.provider or "").lower()
        interval = _UPSTREAM_MIN_INTERVAL.get(prop, 0.0)
        await _throttle_upstream(f"{prop}:{self.base_url}", interval)


    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            async with self._lock:
                if self._client is None or self._client.is_closed:
                    self._client = self._build_client(self.base_url, self._api_key)
        return self._client

    async def _get_embed_client(self) -> httpx.AsyncClient:
        # 未单独配置 embedding 服务商时，与 chat 共用同一个连接池
        if not self._embed_is_separate:
            return await self._get_client()
        if self._embed_client is None or self._embed_client.is_closed:
            async with self._lock:
                if self._embed_client is None or self._embed_client.is_closed:
                    self._embed_client = self._build_client(
                        self.embed_base_url, self._embed_api_key
                    )
        return self._embed_client

    @property
    def native_base_url(self) -> str:
        """原生（DashScope 风格）端点根。

        token-plan 的 base_url 配的是 `.../compatible-mode/v1`（给 chat 用的
        OpenAI 兼容前缀），而 TTS/ASR 走 `.../api/v1/services/...`，两者不共享
        前缀。这里把 `/compatible-mode/v1` 尾巴剥掉，得到纯 host 根，供原生
        路径拼接。没有该后缀时原样返回（标准 DashScope 部署直接就是根）。
        """
        base = self.base_url
        for suffix in ("/compatible-mode/v1", "/compatible-mode"):
            if base.endswith(suffix):
                return base[: -len(suffix)].rstrip("/")
        return base

    @property
    def audio_protocol(self) -> str:
        """音频端点协议判定：native（DashScope 原生）| openai（兼容）。

        订阅型 token-plan / DashScope 端点只认原生 services 路径（兼容路径
        一律 400）；其余 OpenAI 兼容端点（如自建网关，内部自带原生协议
        适配器）走标准 /audio/speech + /audio/transcriptions。按 host 特征
        判定，与网关侧 is_qianwen_audio_channel 的口径一致。
        """
        base = self.base_url.lower()
        markers = ("token-plan", "maas.aliyuncs", "qianwenaiapi", "dashscope")
        return "native" if any(m in base for m in markers) else "openai"

    async def _get_native_client(self) -> httpx.AsyncClient:
        """原生端点连接池（base_url = native_base_url，密钥与主配置相同）。

        follow_redirects=True 是必须的：TTS 产物是 OSS 临时链接，下载时可能
        经历 30x 跳转；不开跳转会把一个能用的音频判成下载失败。

        **不设默认 Content-Type**：JSON 请求由 `json=` 自动生成
        application/json，multipart 由 `files=` 自动生成带 boundary 的
        content-type；池级写死 json 类型会把 multipart 的 boundary 顶掉
        （httpx 的 Request._prepare 对默认头走 setdefault，先入为主）。
        """
        if self._native_client is None or self._native_client.is_closed:
            async with self._lock:
                if self._native_client is None or self._native_client.is_closed:
                    headers: dict[str, str] = dict(self.extra_headers.items())
                    if self._api_key:
                        headers["Authorization"] = f"Bearer {self._api_key}"
                    self._native_client = httpx.AsyncClient(
                        base_url=self.native_base_url,
                        timeout=httpx.Timeout(max(self.timeout, 90.0), connect=15.0),
                        headers=headers,
                        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                        follow_redirects=True,
                    )
        return self._native_client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        if self._embed_client is not None and not self._embed_client.is_closed:
            await self._embed_client.aclose()
        self._embed_client = None
        if self._native_client is not None and not self._native_client.is_closed:
            await self._native_client.aclose()
        self._native_client = None

    def _path(self, kind: str, default: str) -> str:
        """取该能力实际使用的请求路径，服务商覆盖优先。"""
        override = (self.paths.get(kind) or "").strip()
        return override or default

    def _ensure_ready(self) -> None:
        if not self.configured:
            raise LLMNotConfiguredError(
                "AI 未配置：请在 .env 设置 AI_API_KEY（以及需要的 AI_BASE_URL / AI_CHAT_MODEL）"
            )

    @staticmethod
    def _exc_text(exc: Exception) -> str:
        """异常的可读文本。

        `str(httpx.ReadTimeout())` 是空字符串 —— 直接塞进错误消息会得到
        「LLM 调用失败（已重试 2 次）：」，冒号后什么都没有，
        用户和日志都拿不到任何线索。类型名至少能区分超时 / 连接失败 / 协议错。
        """
        text = str(exc).strip()
        if text:
            return text
        name = type(exc).__name__
        if isinstance(exc, httpx.TimeoutException):
            return f"{name}（AI 服务未在超时时间内返回）"
        return name

    async def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """带指数退避的 POST。只对可重试错误重试（429 / 5xx / 网络超时）。

        `timeout` / `max_retries` 可按调用覆盖，原因：默认 60s 是给普通补全
        定的，长文改写（公众号 800~1500 字）单次就要 60s 以上，用默认值
        会稳定超时 —— 而重试只是把同一个超时再等一遍，最后报出来的还是一句
        没有信息的空错误。
        """
        self._ensure_ready()
        await self._queue_slot()
        http = client if client is not None else await self._get_client()
        retries = self.max_retries if max_retries is None else max(0, max_retries)
        # 注意：不能写 timeout=timeout，httpx 里 None 表示「不超时」，
        # 必须整体省略这个参数才会沿用 client 的默认值
        req_kwargs: dict[str, Any] = (
            {} if timeout is None else {"timeout": httpx.Timeout(timeout, connect=15.0)}
        )
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = await http.post(path, json=payload, **req_kwargs)
                if resp.status_code in (429, 500, 502, 503, 504):
                    # 服务端限流或抖动：退避重试
                    raise _RetryableError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                if resp.status_code >= 400:
                    # 4xx（鉴权/参数错）重试无意义
                    if resp.status_code in (400, 404, 422):
                        # 这几个码的含义是「请求本身不被接受」，不是服务故障：
                        # 模型不支持、套餐不含该能力、参数非法。归成专门异常，
                        # 上层才能给出「去改绑定/充值」而不是「稍后重试」的提示。
                        raise LLMUnsupportedError(
                            f"HTTP {resp.status_code}: {resp.text[:500]}"
                        ) from None
                    if _is_gateway_block(resp):
                        # 403 + HTML = 前置网关风控（按 IP 拦），不是权限错。
                        # 归为暂时性错误，轮换才能换下一家而不是整条链一起失败。
                        raise LLMTransientError(
                            f"上游网关拦截（HTTP 403 HTML，疑似 IP 风控）：{resp.text[:160]}"
                        )
                    raise LLMError(f"HTTP {resp.status_code}: {resp.text[:500]}")
                return resp.json()
            except _RetryableError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.retry", attempt=attempt + 1, wait=backoff, error=self._exc_text(exc)
                )
                await asyncio.sleep(backoff)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.network_retry",
                    attempt=attempt + 1,
                    timeout=timeout or self.timeout,
                    error=self._exc_text(exc),
                )
                await asyncio.sleep(backoff)

        detail = self._exc_text(last_exc) if last_exc is not None else "未知错误"
        raise LLMTransientError(f"LLM 调用失败（已重试 {retries} 次）：{detail}")

    async def _get(
        self,
        path: str,
        *,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """带指数退避的 GET。

        视频任务轮询用它：一次网络抖动不该让整个任务判定失败 —— 任务在
        服务商那边还在跑，我们这边报错只会让用户重提交、白花一次钱。
        所以这里的重试比 POST 更宽容（GET 无副作用，重试代价为零）。
        """
        self._ensure_ready()
        await self._queue_slot()
        http = await self._get_client()
        retries = self.max_retries if max_retries is None else max(0, max_retries)
        req_kwargs: dict[str, Any] = (
            {} if timeout is None else {"timeout": httpx.Timeout(timeout, connect=15.0)}
        )
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = await http.get(path, **req_kwargs)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise _RetryableError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                if resp.status_code >= 400:
                    if _is_gateway_block(resp):
                        raise LLMTransientError(
                            f"上游网关拦截（HTTP 403 HTML，疑似 IP 风控）：{resp.text[:160]}"
                        )
                    raise LLMError(f"HTTP {resp.status_code}: {resp.text[:500]}")
                return resp.json()
            except _RetryableError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.get_retry", attempt=attempt + 1, wait=backoff, error=self._exc_text(exc)
                )
                await asyncio.sleep(backoff)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.get_network_retry",
                    attempt=attempt + 1,
                    timeout=timeout or self.timeout,
                    error=self._exc_text(exc),
                )
                await asyncio.sleep(backoff)

        detail = self._exc_text(last_exc) if last_exc is not None else "未知错误"
        raise LLMTransientError(f"LLM 请求失败（已重试 {retries} 次）：{detail}")

    # ---------------- 补全 ----------------

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        extra: dict[str, Any] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> LLMResult:
        """单轮/多轮补全。json_mode=True 时尽量让服务端以 JSON 对象作答。

        `timeout` / `max_retries` 透传给 `_post`，供长文生成这类慢调用覆盖
        默认 60s —— 否则模型还在写、客户端已经放弃。
        """
        # 部分服务商（天翼 Xing4.1 等）要求 messages 里出现 "json" 字样才放行
        # response_format=json_object，否则直接 400。补一句兜底，对其他家无害。
        if json_mode and not any(
            "json" in str(m.get("content") or "").lower()
            for m in messages
            if isinstance(m, dict)
        ):
            messages = [*messages, {"role": "user", "content": "请以 JSON 格式返回。"}]

        payload: dict[str, Any] = {
            "model": model or self.chat_model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if json_mode:
            # 主流 OpenAI 兼容服务都支持；不支持的会忽略或报 400，
            # 那种情况下上层 chat_json 的容错解析仍然可用
            payload["response_format"] = {"type": "json_object"}
        if extra:
            payload.update(extra)
        if self.provider == "teleai":
            # Xing4.1-Preview 默认开深度思考，内容生成场景白烧 token；
            # chat 能力参数 thinking=false 时显式关闭（与视觉同一开关）。
            payload["chat_template_kwargs"] = {
                "enable_thinking": bool(self.chat_params.get("thinking", False))
            }

        started = time.monotonic()
        data = await self._post(
            self._path("chat", "/chat/completions"),
            payload,
            timeout=timeout,
            max_retries=max_retries,
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        try:
            choice = data["choices"][0]
            message = choice.get("message") or {}
            text = message.get("content") or ""
            finish_reason = choice.get("finish_reason", "") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"响应结构异常：{str(data)[:300]}") from exc

        # 推理模型（reasoner 类）被 max_tokens 截断时，message 里可能**只有**
        # reasoning_content、没有 content 键。这不是服务异常，是预算不够 ——
        # 报「响应结构异常」会让人去查网络和鉴权，方向完全错。
        if not text.strip():
            reasoning = str(message.get("reasoning_content") or "")
            if finish_reason == "length":
                raise LLMError(
                    "输出被 max_tokens 截断：推理模型的思考过程已占满预算"
                    f"（reasoning {len(reasoning)} 字符），请提高 max_tokens"
                )
            if reasoning.strip():
                raise LLMError(
                    "模型只返回了思考过程、没有正文：请提高 max_tokens 或改用非推理模型"
                )

        u = data.get("usage") or {}
        usage = LLMUsage(
            tokens_in=int(u.get("prompt_tokens") or 0),
            tokens_out=int(u.get("completion_tokens") or 0),
            total_tokens=int(u.get("total_tokens") or 0),
            tokens_cache=extract_cache_tokens(u),
        )
        result = LLMResult(
            text=text,
            model=data.get("model") or payload["model"],
            provider=self.provider,
            usage=usage,
            latency_ms=latency_ms,
            finish_reason=finish_reason,
            raw={k: v for k, v in data.items() if k != "choices"},
        )
        logger.info(
            "llm.chat",
            model=result.model,
            tokens=usage.total_tokens,
            latency_ms=latency_ms,
        )
        return result

    async def chat_json(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        repair_attempts: int = 1,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> tuple[Any, LLMResult]:
        """要求模型输出 JSON，返回 (解析结果, 原始结果)。

        首次解析失败时把错误回灌给模型再试一次（repair_attempts 控制）。
        `timeout` / `max_retries` 透传给底层请求，长文场景要显式放大。
        """
        result = await self.chat(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            timeout=timeout,
            max_retries=max_retries,
        )
        try:
            return extract_json(result.text), result
        except LLMError as exc:
            if repair_attempts <= 0:
                raise
            logger.warning("llm.json_repair", error=str(exc))
            repair_messages = [
                *messages,
                {"role": "assistant", "content": result.text[:4000]},
                {
                    "role": "user",
                    "content": (
                        "上面的输出不是合法 JSON。请只输出一个合法 JSON，"
                        "不要任何解释文字、不要 markdown 代码围栏。"
                    ),
                },
            ]
            repaired = await self.chat(
                repair_messages,
                model=model,
                temperature=0,
                max_tokens=max_tokens,
                json_mode=True,
                timeout=timeout,
                max_retries=max_retries,
            )
            return extract_json(repaired.text), repaired

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        extra: dict[str, Any] | None = None,
        meta_out: dict[str, Any] | None = None,
    ):
        """流式补全：逐段 yield 正文增量（OpenAI 兼容 SSE）。

        与 chat() 的差异：
        - 不做重试 —— 流式无法安全重放（客户端可能已收到一半），失败直接抛 LLMError
        - 结束后把 model/provider/usage/latency/finish_reason 写进 meta_out（若传入），
          供调用方落溯源；服务商流式不给 usage 时按字符长度粗估 tokens_out
        """
        self._ensure_ready()
        await self._queue_slot()
        payload: dict[str, Any] = {
            "model": model or self.chat_model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "stream": True,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if extra:
            payload.update(extra)
        if self.provider == "teleai":
            # Xing4.1-Preview 默认开深度思考，内容生成场景白烧 token；
            # chat 能力参数 thinking=false 时显式关闭（与视觉同一开关）。
            payload["chat_template_kwargs"] = {
                "enable_thinking": bool(self.chat_params.get("thinking", False))
            }

        http = await self._get_client()
        started = time.monotonic()
        parts: list[str] = []
        usage = LLMUsage()
        finish_reason = ""
        resp_model = ""
        try:
            chat_path = self._path("chat", "/chat/completions")
            async with http.stream("POST", chat_path, json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    raise LLMError(f"HTTP {resp.status_code}: {body[:500]}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    u = chunk.get("usage")
                    if isinstance(u, dict):
                        usage = LLMUsage(
                            tokens_in=int(u.get("prompt_tokens") or 0),
                            tokens_out=int(u.get("completion_tokens") or 0),
                            total_tokens=int(u.get("total_tokens") or 0),
                            tokens_cache=extract_cache_tokens(u),
                        )
                    if chunk.get("model"):
                        resp_model = str(chunk["model"])
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
                    delta = (choices[0].get("delta") or {}).get("content")
                    if delta:
                        parts.append(delta)
                        yield delta
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM 流式调用失败：{exc}") from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        if meta_out is not None:
            text = "".join(parts)
            if usage.total_tokens == 0 and text:
                # 多数服务商流式分片不带 usage；按中文密度粗估（约 2 字符/token），误差换体验
                usage = LLMUsage(tokens_out=max(1, round(len(text) / 2)))
            meta_out.update(
                {
                    "model": resp_model or payload["model"],
                    "provider": self.provider,
                    "usage": usage.as_dict(),
                    "latency_ms": latency_ms,
                    "finish_reason": finish_reason,
                }
            )
        logger.info(
            "llm.chat_stream",
            model=resp_model or payload["model"],
            chars=len("".join(parts)),
            latency_ms=latency_ms,
        )

    # ---------------- 向量 ----------------

    async def embed_meta(
        self, texts: list[str], *, model: str | None = None
    ) -> tuple[list[list[float]], dict[str, int]]:
        """批量取向量，并把本次调用的计量信息一起返回。

        元数据**随返回值出去**，不依赖实例属性：`embed_one` 只是批量版的一层
        包装，若把 usage 记在 `self.last_embed_usage` 上，两个协程并发时后一个
        会覆盖前一个，A 的 token 就会被记到 B 头上。

        返回 `(vectors, {"prompt_tokens", "total_tokens", "latency_ms"})`。
        """
        cleaned = [t if isinstance(t, str) else str(t) for t in texts]
        if not cleaned:
            return [], {"prompt_tokens": 0, "total_tokens": 0, "latency_ms": 0}

        payload: dict[str, Any] = {
            "model": model or self.embed_model,
            "input": cleaned,
        }
        if self.embed_params:
            payload.update(self.embed_params)
        # embedding 可能走另一家服务商，用独立连接池
        http = await self._get_embed_client()
        started = time.perf_counter()
        data = await self._post("/embeddings", payload, client=http)
        latency_ms = int((time.perf_counter() - started) * 1000)

        try:
            items = data["data"]
            # 服务端不保证按输入顺序返回，必须按 index 排序
            items = sorted(items, key=lambda x: x.get("index", 0))
            vectors = [item["embedding"] for item in items]
        except (KeyError, TypeError) as exc:
            raise LLMError(f"embedding 响应结构异常：{str(data)[:300]}") from exc

        # 用量：不同服务商字段名不一，能拿到多少算多少，拿不到就留 0
        usage = data.get("usage") if isinstance(data, dict) else None
        meta = {"prompt_tokens": 0, "total_tokens": 0, "latency_ms": latency_ms}
        if isinstance(usage, dict):
            meta["prompt_tokens"] = int(
                usage.get("prompt_tokens") or usage.get("total_tokens") or 0
            )
            meta["total_tokens"] = int(
                usage.get("total_tokens") or usage.get("prompt_tokens") or 0
            )

        if vectors:
            self.detected_dim = len(vectors[0])
            if len(vectors) != len(cleaned):
                raise LLMError(f"embedding 数量不匹配：请求 {len(cleaned)}，返回 {len(vectors)}")
        return vectors, meta

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """批量取向量。空输入直接返回空列表，不发请求。

        `last_embed_usage` 仅为兼容旧调用方保留；新代码请用 `embed_meta`，
        并发下实例属性会被别的请求覆盖。
        """
        vectors, meta = await self.embed_meta(texts, model=model)
        self.last_embed_usage = {
            "prompt_tokens": meta["prompt_tokens"],
            "total_tokens": meta["total_tokens"],
        }
        return vectors

    async def embed_one(self, text: str, *, model: str | None = None) -> list[float]:
        vectors = await self.embed([text], model=model)
        if not vectors:
            raise LLMError("embedding 返回为空")
        return vectors[0]

    async def embed_one_meta(
        self, text: str, *, model: str | None = None
    ) -> tuple[list[float], dict[str, int]]:
        """单条取向量 + 计量信息，并发安全。"""
        vectors, meta = await self.embed_meta([text], model=model)
        if not vectors:
            raise LLMError("embedding 返回为空")
        return vectors[0], meta

    # ---------------- 视觉与图片 ----------------

    async def vision_chat(
        self,
        prompt: str,
        images: list[str],
        *,
        system: str | None = None,
        model: str | None = None,
        detail: str = "auto",
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        """看图说话。images 里每项可为 URL、data: URI 或本地文件路径。

        走的是标准 chat/completions 多模态 messages，任何支持视觉的
        OpenAI 兼容服务（GPT-4o / Qwen-VL / GLM-4V / 本地 vLLM）都能用，
        不需要为视觉单独写一套协议。
        """
        if not images:
            raise LLMError("vision_chat 需要至少一张图片")
        if detail not in ("low", "high", "auto"):
            detail = "auto"

        parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img in images:
            parts.append(
                {"type": "image_url", "image_url": {"url": _to_image_url(img), "detail": detail}}
            )

        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": parts})

        # 天翼星辰的思考模式默认开启：不显式关掉，同一张图要多花几倍 token，
        # 长文抽取还容易在 reasoning 上耗尽预算、正文为空。
        extra: dict[str, Any] = {}
        if self.vision_params.get("thinking") is False:
            extra["chat_template_kwargs"] = {"enable_thinking": False}

        return await self.chat(
            messages,
            model=model,
            max_tokens=max_tokens,
            json_mode=json_mode,
            extra=extra or None,
        )

    async def generate_image(
        self,
        prompt: str,
        *,
        model: str | None = None,
        size: str | None = None,
        quality: str | None = None,
        style: str | None = None,
        n: int = 1,
        response_format: str = "url",
        extra: dict[str, Any] | None = None,
    ) -> ImageResult:
        """文生图（/images/generations）。

        size / quality 是各家差异最大的地方：OpenAI 用 1024x1024 与 hd，
        国内服务常见 1024*1024 与 low/medium/high。所以这两个值不写死，
        由能力参数下发，服务商不认时会返回明确报错，界面上一眼能看出来。

        天翼星辰（provider kind = teleai）是异步协议：提交拿 seq_id 再轮询，
        与 OpenAI 的同步 /images/generations 完全不是一回事，走专用实现。
        """
        if self.provider == "teleai":
            return await self._teleai_generate_image(prompt, size=size, n=n)

        payload: dict[str, Any] = {
            "model": model or self.chat_model,
            "prompt": prompt,
            "n": max(1, min(int(n or 1), 4)),
        }
        if size:
            payload["size"] = size
        if quality:
            payload["quality"] = quality
        if style:
            payload["style"] = style
        if response_format:
            payload["response_format"] = response_format
        if extra:
            payload.update(extra)

        started = time.monotonic()
        try:
            data = await self._post(self._path("image", "/images/generations"), payload)
        except LLMUnsupportedError as e:
            # 服务商不认请求尺寸（如 Kolors 只支持方图/竖图）时退回 1024x1024
            # 重试一次 —— 方图是各家都支持的公倍数，比直接失败强。
            if size and size != "1024x1024" and "image_size" in str(e):
                payload["size"] = "1024x1024"
                data = await self._post(self._path("image", "/images/generations"), payload)
            else:
                raise
        latency_ms = int((time.monotonic() - started) * 1000)

        # 返回形状有两族：OpenAI/火山/Agnes 用 data[]，硅基流动的 Kolors 用
        # images[]。只认 data 会把 Kolors 判成「响应缺少 data」，看着像模型坏了。
        items = data.get("data") or data.get("images") or []
        if not isinstance(items, list) or not items:
            raise LLMError(f"图片生成响应缺少 data/images：{str(data)[:300]}")

        urls: list[str] = []
        b64: list[str] = []
        for it in items:
            if isinstance(it, dict):
                if it.get("url"):
                    urls.append(str(it["url"]))
                elif it.get("b64_json"):
                    b64.append(str(it["b64_json"]))
            elif isinstance(it, str):
                # 少数服务直接回 URL 字符串数组
                urls.append(it)
        revised = ""
        if isinstance(items[0], dict):
            revised = str(items[0].get("revised_prompt") or "")

        logger.info("llm.image", model=payload["model"], count=len(items), latency_ms=latency_ms)
        return ImageResult(
            urls=urls,
            b64=b64,
            revised_prompt=revised,
            model=str(data.get("model") or payload["model"]),
            latency_ms=latency_ms,
            raw={k: v for k, v in data.items() if k != "data"},
        )

    async def _teleai_generate_image(
        self,
        prompt: str,
        *,
        size: str | None = None,
        n: int = 1,
    ) -> ImageResult:
        """天翼星辰 Xing-Image2.0：异步提交 + 轮询回查。

        与 OpenAI 的同步 /images/generations 完全不是一回事，流程是：

        1. `POST /aipaas/mllm/v1/aiGeneratedImage/multimodal`，`seq_id` 由调用方生成，
           同时充当回查用的 `requestId`（两者同值，平台原样回显）
           —— 注意是 `mllm`，不是旧版 `lm/v1/text/picture`：后者会路由到
           已下线的通用文生图算法（2202007），对没开通该算法的应用直接 403
           `10011013 该appid无访问权限`，与额度、密钥无关。
        2. `GET /aipaas/lm/v1/asyncResult/query?requestId=<seq_id>` 轮询
           - `{"code":"990003"}` 任务处理中 —— **不是错误**，继续等
           - `code=10000` 且 `data.status=2` 成功，图在 `data.task_result.out_image`
           - `data.status=3` / `flag=0` 才是失败
        3. `out_image` 是**带 X-Amz 签名的相对路径**，必须拼
           `{base}/aipaas-file/lm` 才能下载，签名 7200 秒后失效 →
           调用方（配图链路）必须立刻下载转存，不能存链接以后再说

        异常分级直接决定会不会重复计费：
        - 提交阶段失败（没拿到 2xx）→ `LLMTransientError`，换下一家是安全的
        - 提交成功但轮询超时 → `LLMTaskTimeoutError`，**不可重试不可换家**
        """
        import uuid as _uuid

        seq_id = f"cenkor-{_uuid.uuid4().hex[:24]}"
        payload: dict[str, Any] = {
            "seq_id": seq_id,
            "task_id": 10001,
            # 天翼只认 7 种比例，按请求尺寸就近归一
            "resolution_ratio": _ratio_for_size(size),
            "prompt": prompt,
            "batch_size": max(1, min(int(n or 1), 4)),
            # 拉模式：不提供 callback_url，由我们主动回查
            "return_mode": 1,
            # quality / task 只能通过 extra_message 透传，顶层字段不认
            "extra_message": [
                {"key": "quality", "value": "midres"},
                {"key": "task", "value": "t2i"},
            ],
        }
        headers: dict[str, str] = {
            "User-Agent": _DEFAULT_UA,
            "Accept": "application/json",
            **self.extra_headers,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        submit_path = self._path("image", "/aipaas/mllm/v1/aiGeneratedImage/multimodal")
        query_path = self._path("image_query", "/aipaas/lm/v1/asyncResult/query")
        started = time.monotonic()

        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(max(self.timeout, 60.0), connect=15.0),
            headers=headers,
            follow_redirects=True,
        ) as cli:
            # ---- 阶段一：提交（此时还没计费，失败可以安全换家）----
            await self._queue_slot()
            try:
                resp = await cli.post(submit_path, json=payload)
            except httpx.HTTPError as exc:
                raise LLMTransientError(f"天翼生图提交失败：{self._exc_text(exc)}") from exc
            if resp.status_code == 429 or resp.status_code >= 500:
                raise LLMTransientError(
                    f"天翼生图提交失败：HTTP {resp.status_code}: {resp.text[:200]}"
                )
            if resp.status_code == 403 and resp.text.lstrip().startswith("<"):
                # 天翼前置网关按 IP 限流：超过阈值后所有请求都返回控制台 HTML 壳，
                # 与密钥、算法权限无关，等一两分钟自动恢复。此时尚未提交任务、
                # 未计费，换家或重试都是安全的。
                raise LLMTransientError(
                    "天翼网关限流（返回 HTML 403，非算法拒绝），请稍后重试"
                )
            if resp.status_code >= 400:
                # 401/403/404 之类：密钥或模型配置问题，换家只会把配置错误掩盖成「全都不通」
                raise LLMUnsupportedError(
                    f"天翼生图提交被拒：HTTP {resp.status_code}: {resp.text[:300]}"
                )

            # ---- 阶段二：轮询（已提交即已计费，下文任何失败都不许重提）----
            deadline = time.monotonic() + max(120.0, float(self.timeout) * 2)
            last: dict[str, Any] = {}
            while time.monotonic() < deadline:
                try:
                    q = await cli.get(query_path, params={"requestId": seq_id})
                    last = q.json()
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning(
                        "llm.image.poll_retry", seq_id=seq_id, err=self._exc_text(exc)
                    )
                    await asyncio.sleep(3)
                    continue

                code = str(last.get("code") or "")
                if code in ("990003", "992008"):
                    # 处理中 / 结果尚未落库，都属于「再等等」
                    await asyncio.sleep(3)
                    continue

                data = last.get("data") or {}
                status = data.get("status")
                task = data.get("task_result") or {}
                if code == "10000" and status == 2:
                    urls = [
                        f"{self.base_url}/aipaas-file/lm/{str(p).lstrip('/')}"
                        for p in (task.get("out_image") or [])
                        if str(p).strip()
                    ]
                    if not urls:
                        raise LLMTaskTimeoutError(
                            f"天翼生图报成功但 out_image 为空（seq_id={seq_id}）"
                        )
                    logger.info(
                        "llm.image.teleai_done",
                        seq_id=seq_id,
                        count=len(urls),
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )
                    return ImageResult(
                        urls=urls,
                        b64=[],
                        revised_prompt=" ".join(
                            str(t) for t in (task.get("out_text") or [])
                        ),
                        model=self.chat_model or "Xing-Image2.0",
                        latency_ms=int((time.monotonic() - started) * 1000),
                        raw={"seq_id": seq_id, "task_result": task},
                    )
                raise LLMError(
                    f"天翼生图失败（seq_id={seq_id}）：code={code} status={status} "
                    f"{last.get('message', '')}"
                )

        raise LLMTaskTimeoutError(
            f"天翼生图轮询超时（seq_id={seq_id}，已耗时 "
            f"{int(time.monotonic() - started)}s）——"
            "任务可能仍在生成，切勿重提以免重复计费"
        )

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
        timeout: float | None = 20.0,
    ) -> RerankResult:
        """重排序：给 query 与一堆候选文档逐对打分。

        与向量检索的本质区别：向量是把 query 和文档**分别**编码再算距离，
        rerank 是把两者**拼在一起**送进模型，能判断「这段话是否真的回答了
        这个问题」，而不只是「用词像不像」。

        响应形状各家有差异（results/relevance_score、data/score），这里抹平。
        默认 20 秒超时是刻意的：精排只是检索链路上的一环，宁可退回向量分，
        也不能把一次搜索拖成半分钟。
        """
        docs = [d for d in (documents or []) if (d or "").strip()]
        if not query or not docs:
            raise LLMError("rerank 需要非空的 query 与 documents")

        payload: dict[str, Any] = {
            "model": model or self.chat_model,
            "query": query,
            "documents": docs,
        }
        if top_n:
            payload["top_n"] = max(1, min(int(top_n), len(docs)))

        started = time.monotonic()
        data = await self._post("/rerank", payload, timeout=timeout)
        latency_ms = int((time.monotonic() - started) * 1000)

        raw_items = data.get("results") or data.get("data") or []
        if not isinstance(raw_items, list) or not raw_items:
            raise LLMError(f"rerank 响应缺少 results：{str(data)[:300]}")

        items: list[RerankItem] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            idx = it.get("index")
            score = it.get("relevance_score", it.get("score"))
            if idx is None or score is None:
                continue
            try:
                items.append(RerankItem(index=int(idx), score=float(score)))
            except (TypeError, ValueError):
                continue
        if not items:
            raise LLMError(f"rerank 响应无法解析分数：{str(data)[:300]}")
        items.sort(key=lambda x: x.score, reverse=True)

        tokens_in = 0
        meta = data.get("meta")
        if isinstance(meta, dict):
            billed = meta.get("tokens")
            if isinstance(billed, dict):
                tokens_in = int(billed.get("input_tokens") or 0)
            elif isinstance(meta.get("billed_units"), dict):
                # Cohere 按「搜索单元」计费，不是 token
                tokens_in = int(meta["billed_units"].get("search_units") or 0)

        logger.info(
            "llm.rerank", model=payload["model"], docs=len(docs), latency_ms=latency_ms
        )
        return RerankResult(
            items=items,
            model=str(data.get("model") or payload["model"]),
            latency_ms=latency_ms,
            usage=LLMUsage(tokens_in=tokens_in, tokens_out=0, total_tokens=tokens_in),
        )

    async def create_video_task(
        self,
        prompt: str,
        *,
        image: str | None = None,
        model: str | None = None,
        ratio: str | None = "16:9",
        duration: int | None = 5,
        resolution: str | None = None,
        watermark: bool | None = False,
        camera_fixed: bool | None = None,
        extra: dict[str, Any] | None = None,
    ) -> VideoTask:
        """提交视频生成任务，立刻返回任务 id（不等产物）。

        带 `image` 就是图生视频（首帧即该图），不带就是文生视频 —— 两种模式
        在服务商侧是同一个端点、同一个参数结构，差别只在 content 里多不多
        一个 image_url 块。所以这里合成一个方法，不拆两份。

        **不能在这里等结果**：一次生成 60~300 秒，uvicorn 前面还有 nginx
        `proxy_read_timeout 60s`，同步等必然 504，而且会把 worker 占死。
        """
        # 天翼 Xing-Video 是另一套协议（{"model","input","parameters"}），
        # 参数走 JSON 而不是 prompt 尾巴，所以整段分出去实现
        if self.provider == "teleai":
            return await self._teleai_create_video_task(
                prompt,
                image=image,
                model=model,
                ratio=ratio,
                duration=duration,
                resolution=resolution,
                watermark=watermark,
            )

        text = _fmt_video_prompt(
            prompt,
            ratio=ratio,
            duration=duration,
            resolution=resolution,
            watermark=watermark,
            camera_fixed=camera_fixed,
        )
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if image:
            content.append({"type": "image_url", "image_url": {"url": _to_image_url(image)}})

        payload: dict[str, Any] = {
            "model": model or self.chat_model,
            "content": content,
        }
        if extra:
            payload.update(extra)

        started = time.monotonic()
        data = await self._post(
            self._path("video", "/contents/generations/tasks"), payload, timeout=60.0
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        task = _video_task_from(data)
        if not task.task_id:
            raise LLMError(f"视频任务提交后没有返回任务 id：{str(data)[:300]}")
        logger.info(
            "llm.video.submitted",
            model=payload["model"],
            task=task.task_id,
            i2v=bool(image),
            latency_ms=latency_ms,
        )
        return task

    async def _teleai_create_video_task(
        self,
        prompt: str,
        *,
        image: str | None = None,
        model: str | None = None,
        ratio: str | None = "16:9",
        duration: int | None = 5,
        resolution: str | None = None,
        watermark: bool | None = False,
    ) -> VideoTask:
        """天翼星辰 Xing-Video2.0 提交（新版协议）。

        与 OpenAI/火山那套 `content:[{type:text}]` + `--ratio` 尾巴完全不同：

        ```
        POST /aipaas/mllm/v1/xingchenVideoGen/video-synthesis
        {"model":"Xing-Video2.1",
         "input":{"prompt":"...", "media":[{"type":"first_frame","url":"..."}]},
         "parameters":{"resolution":"720P","ratio":"16:9","duration":5.0}}
        ```

        三个容易踩的点：
        - `model` 必须写 **Xing-Video2.1**（2.0 是产品名，版本号是 2.1）
        - 参数放 `parameters`，不能塞进 prompt 尾巴（那是火山的口径）
        - 提交只回 `output.task_id`，产物要再查 `/v1/tasks/{id}` 才拿得到
        """
        if model and model.lower().startswith("xing-video"):
            pb_model = model
        else:
            # 库里可能填的是产品名 Xing-Video2.0，统一按平台要求纠正
            pb_model = "Xing-Video2.1"

        body_input: dict[str, Any] = {"prompt": (prompt or "").strip()}
        if image:
            body_input["media"] = [{"type": "first_frame", "url": _to_image_url(image)}]

        params: dict[str, Any] = {}
        if resolution:
            # 天翼只认 480P / 720P，大小写都可能传进来
            params["resolution"] = "480P" if "480" in str(resolution) else "720P"
        if ratio:
            params["ratio"] = str(ratio)
        if duration:
            params["duration"] = float(duration)
        if watermark is not None:
            params["watermark"] = bool(watermark)

        payload: dict[str, Any] = {"model": pb_model, "input": body_input}
        if params:
            payload["parameters"] = params

        submit_path = self._path(
            "video", "/aipaas/mllm/v1/xingchenVideoGen/video-synthesis"
        )
        started = time.monotonic()
        try:
            data = await self._post(submit_path, payload, timeout=60.0)
        except LLMError as exc:
            # 天翼前置网关限流时回的是 403 + HTML 控制台壳，不是 JSON 权限错。
            # 提交阶段还没计费，归为暂时性错误，上层换家/重试都安全。
            msg = str(exc)
            if "HTTP 403" in msg and ("text/html" in msg.lower() or "<!doctype" in msg.lower()):
                raise LLMTransientError(f"天翼网关限流（403 HTML）：{msg[:160]}") from None
            raise
        latency_ms = int((time.monotonic() - started) * 1000)

        if str(data.get("code") or "") not in ("", "10000"):
            # 天翼习惯用 200 + code 表达业务失败，不抛出来会变成「提交成功但没 id」
            raise LLMError(
                f"天翼视频提交失败 code={data.get('code')} msg={str(data.get('message'))[:200]}"
            )

        task = _video_task_from(data)
        if not task.task_id:
            raise LLMError(f"天翼视频提交后没有返回 task_id：{str(data)[:300]}")
        task.model = pb_model
        logger.info(
            "llm.video.submitted",
            model=pb_model,
            task=task.task_id,
            i2v=bool(image),
            latency_ms=latency_ms,
            provider="teleai",
        )
        return task

    async def query_video_task(self, task_id: str) -> VideoTask:
        """查询视频任务状态。

        轮询期间单次失败不该判定任务失败 —— 服务商那边还在跑，我们报错
        只会让运营重新提交、白花一次钱。所以给足重试（4 次），超时也给宽。
        """
        if not task_id:
            raise LLMError("查询视频任务需要 task_id")
        # 查询路径也按服务商覆盖：天翼是
        # /aipaas/lm/v1/asyncResult/query?requestId=xxx 这种查询串形态，
        # 不是 REST 的 /tasks/{id}，所以模板里用 {task_id} 占位。
        default_tpl = (
            "/v1/tasks/{task_id}"
            if self.provider == "teleai"
            else "/contents/generations/tasks/{task_id}"
        )
        tpl = self._path("video_query", default_tpl)
        qpath = tpl.replace("{task_id}", task_id) if "{task_id}" in tpl else f"{tpl.rstrip('/')}/{task_id}"
        data = await self._get(qpath, timeout=30.0, max_retries=4)
        task = _video_task_from(data)
        if not task.task_id:
            task.task_id = task_id
        if task.video_url:
            task.video_url = self._teleai_file_url(task.video_url)
        return task

    def _teleai_file_url(self, rel: str) -> str:
        """天翼产物给的是**相对路径 + X-Amz 签名**，必须拼代理前缀才可下载。

        签名 7200 秒失效，所以调用方拿到就地下载转存，绝不能存链接。
        """
        rel = (rel or "").strip()
        if not rel or rel.startswith(("http://", "https://")):
            return rel
        if self.provider != "teleai":
            return rel
        if not rel.startswith("/"):
            rel = "/" + rel
        return f"{self.base_url}/aipaas-file/lm{rel}"

    async def download_to_file(self, url: str, path: Path, *, timeout: float = 600.0) -> int:
        """把远程大文件流式落到本地，返回字节数。

        为什么不用 `generate_image` 那套 `resp.content`：视频动辄 10~50MB，
        整个读进内存既浪费又是并发风险（同时 3 个任务就是 150MB 常驻）。
        这里边收边写，内存占用是一个 chunk 的大小。

        产物 URL 有效期通常 24 小时，所以拿到就得立刻落盘/落库，不能存 URL。
        """
        if not url:
            raise LLMError("下载地址为空")
        total = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20.0)) as client:
            async with client.stream("GET", url, follow_redirects=True) as resp:
                if resp.status_code >= 400:
                    raise LLMError(f"下载失败 HTTP {resp.status_code}: {url[:150]}")
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("wb") as f:
                    async for chunk in resp.aiter_bytes(1024 * 256):
                        f.write(chunk)
                        total += len(chunk)
        if not total:
            raise LLMError(f"下载到的文件为空：{url[:150]}")
        logger.info("llm.video.downloaded", bytes=total, path=str(path))
        return total

    # ---------------- 语音（DashScope 原生协议） ----------------
    #
    # 为什么不走 OpenAI 兼容的 /audio/speech、/audio/transcriptions：
    # 订阅型 token-plan 端点**只认**原生 services 路径，兼容路径一律 400
    # （url error / 空体）。而标准 dashscope host 又不认订阅的 sk-sp- key（401）。
    # 结论：TTS/ASR 必须用「provider 的订阅 host + 原生路径」这一组合。

    async def _post_native(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
        max_retries: int | None = None,
        files: dict[str, Any] | None = None,
        expect: str = "json",
    ) -> Any:
        """原生/兼容音频端点的 POST，复用 _post 的重试/退避语义。

        与 _post 的差别：连接池（native_base_url）、可选 multipart（files）、
        可选原始二进制响应（expect="raw" 返回 httpx.Response）。错误码归类
        保持一致：429/5xx 退避重试，400/404/422 归 LLMUnsupportedError（换模型
        或换套餐才有用，重试无意义），其余 4xx 归 LLMError。
        """
        self._ensure_ready()
        await self._queue_slot()
        http = await self._get_native_client()
        retries = self.max_retries if max_retries is None else max(0, max_retries)
        req_kwargs: dict[str, Any] = (
            {} if timeout is None else {"timeout": httpx.Timeout(timeout, connect=15.0)}
        )
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                if files is not None:
                    # multipart：Content-Type 由 httpx 按 files= 自动生成（带
                    # boundary），客户端池级不得写死，否则会顶掉它。
                    resp = await http.post(
                        path,
                        data={k: v for k, v in payload.items() if not isinstance(v, (dict, list))},
                        files=files,
                        **req_kwargs,
                    )
                else:
                    resp = await http.post(path, json=payload, **req_kwargs)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise _RetryableError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                if resp.status_code >= 400:
                    if resp.status_code in (400, 404, 422):
                        raise LLMUnsupportedError(
                            f"HTTP {resp.status_code}: {resp.text[:500]}"
                        ) from None
                    raise LLMError(f"HTTP {resp.status_code}: {resp.text[:500]}")
                return resp if expect == "raw" else resp.json()
            except _RetryableError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.native_retry", attempt=attempt + 1, wait=backoff,
                    error=self._exc_text(exc),
                )
                await asyncio.sleep(backoff)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt >= retries:
                    break
                backoff = min(2**attempt * 1.0, 8.0)
                logger.warning(
                    "llm.native_network_retry", attempt=attempt + 1,
                    error=self._exc_text(exc),
                )
                await asyncio.sleep(backoff)

        detail = self._exc_text(last_exc) if last_exc is not None else "未知错误"
        raise LLMError(f"语音调用失败（已重试 {retries} 次）：{detail}")

    async def speech(
        self,
        text: str,
        *,
        model: str | None = None,
        voice: str = "longanhuan_v3.6",
        audio_format: str = "mp3",
        sample_rate: int = 22050,
        timeout: float | None = 90.0,
    ) -> SpeechResult:
        """文本转语音（TTS），返回音频二进制 + 计量。

        按端点协议自动分发：
        - DashScope/token-plan（native）：`POST /api/v1/services/audio/tts/
          SpeechSynthesizer`，响应里 `output.audio.url` 是 OSS **临时链接**
          （约 30 分钟过期），立刻下载成 bytes 返回，绝不把 URL 当产物存库。
        - 其余 OpenAI 兼容端点（如自建网关）：`POST /audio/speech`，响应
          本身就是音频流。
        """
        content = (text or "").strip()
        if not content:
            raise LLMError("speech 需要非空文本")
        use_model = model or self.chat_model

        if self.audio_protocol == "openai":
            started = time.monotonic()
            resp = await self._post_native(
                "/audio/speech",
                {
                    "model": use_model,
                    "input": content,
                    "voice": voice,
                    "response_format": audio_format,
                },
                timeout=timeout,
                expect="raw",
            )
            audio = resp.content
            if not audio:
                raise LLMError("TTS 兼容端点返回空音频")
            latency_ms = int((time.monotonic() - started) * 1000)
            ct = str(resp.headers.get("content-type") or "").split(";")[0].strip()
            logger.info(
                "llm.speech", model=use_model, bytes=len(audio),
                format=audio_format, latency_ms=latency_ms, protocol="openai",
            )
            return SpeechResult(
                audio=audio,
                format=audio_format,
                content_type=ct or f"audio/{audio_format}",
                model=use_model,
                latency_ms=latency_ms,
                usage=LLMUsage(),
                raw={"protocol": "openai", "characters": len(content)},
            )

        payload = {
            "model": use_model,
            "input": {
                "text": content,
                "voice": voice,
                "format": audio_format,
                "sample_rate": sample_rate,
            },
        }
        started = time.monotonic()
        data = await self._post_native(
            "/api/v1/services/audio/tts/SpeechSynthesizer", payload, timeout=timeout
        )
        audio_meta = (data.get("output") or {}).get("audio") or {}
        url = str(audio_meta.get("url") or "")
        if not url:
            raise LLMError(f"TTS 响应缺少 output.audio.url：{str(data)[:300]}")

        # 下载 OSS 签名临时链接。**必须用不带 Authorization 头的干净客户端**：
        # 签名 URL 自带鉴权（Expires+Signature），再叠加 Bearer 头会被 OSS 判为
        # 冲突直接 403。链接约 30 分钟过期，拿到就得立刻下载。
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout or 90.0, connect=15.0), follow_redirects=True
        ) as dl:
            resp = await dl.get(url)
        if resp.status_code >= 400 or not resp.content:
            raise LLMError(
                f"TTS 音频下载失败 HTTP {resp.status_code}：{url[:150]}"
            )
        audio = resp.content
        latency_ms = int((time.monotonic() - started) * 1000)

        u = data.get("usage") or {}
        usage = LLMUsage(
            tokens_in=int(u.get("input_tokens") or 0),
            tokens_out=int(u.get("output_tokens") or 0),
            total_tokens=int(u.get("total_tokens") or 0),
        )
        ct = str(resp.headers.get("content-type") or "").split(";")[0].strip()
        logger.info(
            "llm.speech", model=payload["model"], bytes=len(audio),
            format=audio_format, latency_ms=latency_ms, protocol="native",
        )
        return SpeechResult(
            audio=audio,
            format=audio_format,
            content_type=ct or f"audio/{audio_format}",
            expires_at=int(audio_meta.get("expires_at") or 0),
            model=str(data.get("model") or payload["model"]),
            latency_ms=latency_ms,
            usage=usage,
            raw={k: v for k, v in data.items() if k != "output"},
        )

    async def transcribe(
        self,
        audio: bytes | str,
        *,
        model: str | None = None,
        audio_format: str = "mp3",
        language: str | None = "zh",
        timeout: float | None = 120.0,
    ) -> TranscribeResult:
        """语音识别（ASR），返回转写文本 + 词级时间戳 + 计量。

        按端点协议自动分发：
        - DashScope/token-plan（native）：`POST /api/v1/services/aigc/
          multimodal-generation/generation`，音频以 data URI 放进 messages。
        - 其余 OpenAI 兼容端点（如自建网关）：`POST /audio/transcriptions`
          multipart 上传。

        `audio` 既可传二进制，也可传已备好的 data URI / http URL（原生路径
        直接透传；兼容路径会先把 URL 拉下来再上传）。
        """
        use_model = model or self.chat_model
        started = time.monotonic()

        if self.audio_protocol == "openai":
            audio_bytes, filename = _resolve_audio_bytes(audio, audio_format)
            files = {"file": (filename, audio_bytes, _mime_for(filename, audio_format))}
            form: dict[str, Any] = {"model": use_model}
            if language and not isinstance(language, list):
                form["language"] = str(language)
            data = await self._post_native(
                "/audio/transcriptions",
                form,
                files=files,
                timeout=timeout,
            )
            latency_ms = int((time.monotonic() - started) * 1000)
            text_out = _extract_transcript_text(data)
            if not text_out:
                raise LLMError(f"ASR 响应缺少转写文本：{str(data)[:300]}")
            words = _extract_transcript_words(data)
            usage = LLMUsage()
            logger.info(
                "llm.transcribe", model=use_model, chars=len(text_out),
                words=len(words), latency_ms=latency_ms, protocol="openai",
            )
            return TranscribeResult(
                text=text_out,
                words=words,
                model=use_model,
                latency_ms=latency_ms,
                usage=usage,
                raw=data if isinstance(data, dict) else {"raw": str(data)[:500]},
            )

        data_uri = _to_audio_data_uri(audio, audio_format)
        parameters: dict[str, Any] = {"format": audio_format}
        if language:
            parameters["language_hints"] = (
                language if isinstance(language, list) else [language]
            )
        payload = {
            "model": use_model,
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_audio", "input_audio": {"data": data_uri}}
                        ],
                    }
                ]
            },
            "parameters": parameters,
        }
        data = await self._post_native(
            "/api/v1/services/aigc/multimodal-generation/generation",
            payload,
            timeout=timeout,
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        out = data.get("output") if isinstance(data.get("output"), dict) else {}
        text_out = str(out.get("text") or data.get("text") or "")
        sentence = out.get("sentence") if isinstance(out.get("sentence"), dict) else {}
        words: list[TranscribeWord] = []
        for w in sentence.get("words") or []:
            if not isinstance(w, dict):
                continue
            words.append(
                TranscribeWord(
                    text=str(w.get("text") or ""),
                    begin_time=int(w.get("begin_time") or 0),
                    end_time=int(w.get("end_time") or 0),
                    punctuation=str(w.get("punctuation") or ""),
                )
            )
        if not text_out and not words:
            raise LLMError(f"ASR 响应缺少转写文本：{str(data)[:300]}")

        u = data.get("usage") or {}
        # ASR 按音频时长（秒）计费，字段是 usage.duration；没有 token 概念。
        duration = float(u.get("duration") or 0)
        usage = LLMUsage()
        logger.info(
            "llm.transcribe", model=payload["model"], chars=len(text_out),
            words=len(words), duration=duration, latency_ms=latency_ms,
            protocol="native",
        )
        return TranscribeResult(
            text=text_out,
            words=words,
            duration=duration,
            model=str(data.get("model") or payload["model"]),
            latency_ms=latency_ms,
            usage=usage,
            raw={k: v for k, v in data.items() if k != "output"},
        )


def _mime_for(filename: str, fallback_format: str) -> str:
    return mimetypes.guess_type(filename)[0] or f"audio/{fallback_format}"


def _resolve_audio_bytes(audio: bytes | str, audio_format: str) -> tuple[bytes, str]:
    """把音频引用取成 (bytes, 文件名)，供 multipart 上传。"""
    if isinstance(audio, (bytes, bytearray)):
        b = bytes(audio)
        if not b:
            raise LLMError("transcribe 收到空音频")
        return b, f"audio.{audio_format}"

    text = (audio or "").strip()
    if not text:
        raise LLMError("transcribe 需要音频内容或引用")
    if text.startswith("data:"):
        header, _, b64 = text.partition(",")
        try:
            raw = base64.b64decode(b64)
        except (binascii.Error, ValueError) as exc:
            raise LLMError(f"data URI 解码失败：{exc}") from None
        ext = audio_format
        if "audio/" in header:
            guessed = header.split("audio/", 1)[1].split(";", 1)[0].strip()
            ext = guessed or audio_format
        return raw, f"audio.{ext}"
    if text.startswith(("http://", "https://")):
        with httpx.Client(timeout=90.0, follow_redirects=True) as client:
            resp = client.get(text)
        if resp.status_code >= 400 or not resp.content:
            raise LLMError(f"音频下载失败 HTTP {resp.status_code}：{text[:150]}")
        name = Path(text.split("?", 1)[0]).name or f"audio.{audio_format}"
        return resp.content, name
    path = Path(text)
    if not path.is_file():
        raise LLMError(f"音频既不是 URL 也不存在于本地：{text[:120]}")
    return path.read_bytes(), path.name


def _extract_transcript_text(data: Any) -> str:
    """OpenAI 兼容转写响应的文本提取，兼容纯文本与 verbose_json。"""
    if isinstance(data, str):
        return data.strip()
    if not isinstance(data, dict):
        return ""
    for key in ("text", "transcript"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    segments = data.get("segments")
    if isinstance(segments, list):
        parts = [str(s.get("text") or "") for s in segments if isinstance(s, dict)]
        return "".join(parts).strip()
    return ""


def _extract_transcript_words(data: Any) -> list[TranscribeWord]:
    """从 verbose_json 的 words/segments 里提词级时间戳（秒 → 毫秒）。"""
    words: list[TranscribeWord] = []
    if not isinstance(data, dict):
        return words
    raw_words = data.get("words")
    if isinstance(raw_words, list):
        for w in raw_words:
            if not isinstance(w, dict):
                continue
            words.append(
                TranscribeWord(
                    text=str(w.get("word") or w.get("text") or ""),
                    begin_time=int(float(w.get("start") or w.get("begin_time") or 0) * 1000),
                    end_time=int(float(w.get("end") or w.get("end_time") or 0) * 1000),
                )
            )
        return words
    segments = data.get("segments")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            words.append(
                TranscribeWord(
                    text=str(seg.get("text") or ""),
                    begin_time=int(float(seg.get("start") or 0) * 1000),
                    end_time=int(float(seg.get("end") or 0) * 1000),
                )
            )
    return words


def _to_audio_data_uri(audio: bytes | str, audio_format: str) -> str:
    """把音频引用归一成 data URI。

    - bytes：直接 base64 编码
    - str 且已是 data: URI 或 http(s) URL：原样透传（服务端支持远程 URL）
    - str 本地路径：读出来编码
    """
    if isinstance(audio, (bytes, bytearray)):
        b = bytes(audio)
        if not b:
            raise LLMError("transcribe 收到空音频")
        return f"data:audio/{audio_format};base64,{base64.b64encode(b).decode('ascii')}"

    text = (audio or "").strip()
    if not text:
        raise LLMError("transcribe 需要音频内容或引用")
    if text.startswith(("http://", "https://", "data:")):
        return text
    path = Path(text)
    if not path.is_file():
        raise LLMError(f"音频既不是 URL 也不存在于本地：{text[:120]}")
    mime = mimetypes.guess_type(path.name)[0] or f"audio/{audio_format}"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


@dataclass(slots=True)
class TranscribeWord:
    """ASR 词级时间戳单元。begin/end 单位毫秒。"""

    text: str = ""
    begin_time: int = 0
    end_time: int = 0
    punctuation: str = ""


@dataclass
class TranscribeResult:
    """语音识别结果。duration 是音频秒数（计费依据，非 token）。"""

    text: str = ""
    words: list[TranscribeWord] = field(default_factory=list)
    duration: float = 0.0
    model: str = ""
    latency_ms: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpeechResult:
    """语音合成结果。audio 是音频二进制（已从临时 URL 下载）。"""

    audio: bytes = b""
    format: str = "mp3"
    content_type: str = "audio/mpeg"
    # 服务商产物链接的过期时间戳（秒）。仅作记录——audio 已落地，不依赖它。
    expires_at: int = 0
    model: str = ""
    latency_ms: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.audio


@dataclass
class VideoTask:
    """视频生成任务的状态快照。

    和 `ImageResult` 的根本差别：生图是一次请求一次结果，视频**没有同步形态**。
    服务商返回的是一个任务 id，产物要再查一次才拿得到，而且产物 URL 通常
    只有 24 小时有效期 —— 拿到就得立刻落库，不能存 URL 当引用。

    `status` 归一成五个值，屏蔽各家的叫法差异（火山 queued/running/succeeded/
    failed/cancelled，其它家 processing/error/success 之类）。
    """

    task_id: str = ""
    status: str = "queued"
    video_url: str = ""
    cover_url: str = ""
    error: str = ""
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    # 已经结束的状态：成功、失败、取消
    TERMINAL = ("succeeded", "failed", "canceled")

    @property
    def done(self) -> bool:
        return self.status in self.TERMINAL

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


_STATUS_ALIASES = {
    "queued": "queued",
    "pending": "queued",
    "submitted": "queued",
    "running": "running",
    "processing": "running",
    "in_progress": "running",
    "succeeded": "succeeded",
    "success": "succeeded",
    "completed": "succeeded",
    "done": "succeeded",
    "failed": "failed",
    "error": "failed",
    "canceled": "canceled",
    "cancelled": "canceled",
}


def _norm_video_status(raw: str) -> str:
    return _STATUS_ALIASES.get(str(raw or "").strip().lower(), "running")


def _video_task_from(data: dict[str, Any]) -> VideoTask:
    """把服务商响应归一成 VideoTask。

    火山把产物放在 `content.video_url`，失败原因在 `error.message`；
    有些网关会直接给顶层 `video_url` / `url`。三种都试，都不改响应原文 ——
    原文留在 `raw` 里，出问题能一眼看到服务商到底回了什么。
    """
    content = data.get("content") if isinstance(data.get("content"), dict) else {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    # 天翼新版协议把结果包在 output 里：output.task_id / task_status / video_url
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    video_url = (
        content.get("video_url")
        or content.get("url")
        or output.get("video_url")
        or output.get("url")
        or data.get("video_url")
        or data.get("url")
        or ""
    )
    cover_url = (
        content.get("cover_url")
        or content.get("poster_url")
        or output.get("cover_url")
        or data.get("cover_url")
        or ""
    )
    return VideoTask(
        task_id=str(data.get("id") or data.get("task_id") or output.get("task_id") or ""),
        status=_norm_video_status(
            data.get("status") or output.get("task_status") or data.get("task_status")
        ),
        video_url=str(video_url or ""),
        cover_url=str(cover_url or ""),
        error=str(
            err.get("message")
            or output.get("message")
            or data.get("message")
            or data.get("error_message")
            or ""
        ),
        model=str(data.get("model") or output.get("model") or ""),
        raw=data,
    )


def _fmt_video_prompt(
    prompt: str,
    *,
    ratio: str | None,
    duration: int | None,
    resolution: str | None,
    watermark: bool | None,
    camera_fixed: bool | None,
) -> str:
    """把参数拼成火山要求的 `--key value` 尾巴。

    为什么不用顶层 JSON 字段：火山 Seedance 只认文本里的 `--ratio` 这类指令，
    顶层多塞 `ratio` / `duration` 会直接 400 UnknownParameter。所以参数
    必须并进 prompt，代价是 prompt 里不能出现形如 `--xxx` 的正文。
    """
    parts = [prompt.strip()]
    if ratio:
        parts.append(f"--ratio {ratio}")
    if duration:
        parts.append(f"--duration {int(duration)}")
    if resolution:
        parts.append(f"--resolution {resolution}")
    if watermark is not None:
        parts.append(f"--watermark {'true' if watermark else 'false'}")
    if camera_fixed is not None:
        parts.append(f"--camerafixed {'true' if camera_fixed else 'false'}")
    return " ".join(p for p in parts if p)


@dataclass(slots=True)
class RerankItem:
    """单条候选的精排结果。index 是它在传入 documents 里的下标。"""

    index: int
    score: float


@dataclass(slots=True)
class RerankResult:
    items: list[RerankItem] = field(default_factory=list)
    model: str = ""
    latency_ms: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)

    def order(self) -> list[int]:
        """按相关度降序的下标序列。"""
        return [it.index for it in self.items]

    def score_map(self) -> dict[int, float]:
        return {it.index: it.score for it in self.items}


@dataclass
class ImageResult:
    """图片生成结果。

    服务商两种返回习惯：给 URL（多数）或给 b64_json（部分国内服务）。
    这里两个都留着，调用方按需取，不做隐式转换。
    """

    urls: list[str] = field(default_factory=list)
    b64: list[str] = field(default_factory=list)
    revised_prompt: str = ""
    model: str = ""
    latency_ms: int = 0
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.urls and not self.b64


# 天翼星辰 Xing-Image2.0 只认这 7 种宽高比，别的值直接报参数错误
_TELEAI_RATIOS: list[tuple[int, int]] = [
    (1, 1), (16, 9), (9, 16), (4, 3), (3, 4), (2, 3), (3, 2),
]


def _ratio_for_size(size: str | None) -> list[int]:
    """把 "1280x720" 这类尺寸归一成天翼认的比例（宽, 高）。

    各家生图接口对尺寸的表达完全不同：OpenAI 收 "1024x1024"，天翼收
    `[16, 9]`。这里按最接近的比例取整，缺省给横版 16:9 —— 配图场景
    （文章头图、og_image）都是横图，竖图只在 explicitly 要求时出现。
    """
    m = re.match(r"^\s*(\d+)\s*[xX*×]\s*(\d+)\s*$", size or "")
    if not m:
        return [16, 9]
    w, h = int(m.group(1)), int(m.group(2))
    if not w or not h:
        return [16, 9]
    target = w / h
    best = min(_TELEAI_RATIOS, key=lambda r: abs(r[0] / r[1] - target))
    return [best[0], best[1]]


def _to_image_url(src: str) -> str:
    """把图片引用归一成 OpenAI 接受的 image_url。

    支持三种形式：http(s) URL、data: URI、本地文件路径（读出来转 base64）。
    """
    text = (src or "").strip()
    if not text:
        raise LLMError("图片引用为空")
    if text.startswith(("http://", "https://", "data:")):
        return text

    path = Path(text)
    if not path.is_file():
        raise LLMError(f"图片既不是 URL 也不存在于本地：{text[:120]}")
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


class _RetryableError(Exception):
    """内部标记：该错误值得重试"""


# --------------------------------------------------------------------------
# 单例
# --------------------------------------------------------------------------
_llm: LLMClient | None = None
# 按能力缓存的客户端。key = "<capability>:<api_key 指纹>"——把密钥指纹放进 key，
# 是为了让「后台换了密钥」自动失效旧连接池，否则新 key 永远不生效，很容易踩。
#
# 这里保留哈希、不放原文：缓存键常年出现在调试输出、异常 locals、内存 dump 里，
# 一旦是原文就等于把密钥散落各处。哈希的用途是「区分不同密钥」而非「保护口令」，
# 故不适用 CWE-916 要求的慢哈希（PBKDF2/Argon2）——刻意豁免。
_cap_clients: dict[str, LLMClient] = {}


def _key_fingerprint(api_key: str) -> str:
    """把 API Key 收敛成定长指纹，避免密钥原文进入进程内的缓存键。

    Args:
        api_key: 服务商 API Key 原文，可能为空。

    Returns:
        完整 sha256 十六进制摘要（64 字符）。用全长而非截断：截断到 10 位只有
        40 bit，理论上存在碰撞，碰撞后果是「换了密钥却复用旧客户端」——正是这段
        缓存最需要避免的情形。
    """
    # codeql[py/weak-sensitive-data-hashing] -- 仅作内存缓存键的派生标识（区分用途），
    # 不是口令存储/校验，无需慢哈希；原文不落盘、不进日志。
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()


def _client_for(capability: str, ep: Any) -> LLMClient:
    """按端点构造或复用客户端。

    缓存键必须带上 base_url 与 provider_id：轮换时同一能力下有多家服务商，
    只按能力名 + 密钥指纹做键，会把 A 家的连接池与 base_url 复用到 B 家 ——
    请求打到错误域名，而且不会报错，只会返回别家的结果或一个莫名其妙的 404。
    """
    sig = (
        f"{capability}:{getattr(ep, 'provider_id', None) or 0}:"
        f"{ep.base_url}:{_key_fingerprint(ep.api_key or '')}"
    )
    cached = _cap_clients.get(sig)
    if cached is not None:
        return cached

    # 配置变了：先关掉该能力下的旧客户端，否则换几次 key 就攒几个连接池
    for stale in [k for k in _cap_clients if k.startswith(f"{capability}:")]:
        old = _cap_clients.pop(stale)
        try:
            asyncio.get_running_loop().create_task(old.aclose())
        except RuntimeError:
            # 同步上下文（脚本/CLI）里没法 await，交给 GC
            pass

    client = LLMClient(
        base_url=ep.base_url,
        api_key=ep.api_key,
        chat_model=ep.model,
        embed_model=ep.model if capability == "embedding" else "",
        provider=ep.kind or "openai",
        timeout=ep.timeout,
        max_retries=ep.max_retries,
        temperature=float(ep.params.get("temperature", 0.3)),
        extra_headers=ep.extra_headers,
        paths=dict(getattr(ep, "paths", None) or {}),
        embed_params=ep.params if capability == "embedding" else None,
        vision_params=ep.params if capability == "vision" else None,
        chat_params=ep.params if capability == "chat" else None,
    )
    _cap_clients[sig] = client
    logger.debug("llm.client_built", capability=capability, model=ep.model, source=ep.source)
    return client


def get_llm_for(capability: str) -> LLMClient:
    """按能力取客户端（chat / embedding / vision / image ...）。

    配置来源由 registry 决定：后台可视化配置优先，其次是 .env。
    未配置时抛 LLMNotConfiguredError，让上层降级而不是 500。
    """
    from cenkor_admin.apps.cms.ai.registry import get_endpoint

    ep = get_endpoint(capability)
    if ep is None:
        raise LLMNotConfiguredError(
            f"能力「{capability}」尚未配置：请在后台 AI 设置里绑定服务商与模型"
        )

    return _client_for(capability, ep)


async def call_with_failover(
    capability: str,
    call: Callable[[LLMClient], Awaitable[Any]],
    *,
    label: str = "",
) -> Any:
    """在轮换链上依次尝试，返回第一个成功的结果。

    只有 LLMTransientError（429 / 5xx / 超时 / 连接断）才换下一家：
    - LLMUnsupportedError：参数或模型不被接受，换一家大概率同样失败，
      而且会把「配置错了」掩盖成「全都连不上」
    - 其它 LLMError（典型是 401/403）：密钥或权限问题，换一家只会更乱

    注意：这个方法只适合**幂等**调用。异步任务（视频/生图）的提交与轮询
    不能放进来 —— 提交成功但轮询超时是最常见的形态，换一家重提等于重复计费。
    """
    from cenkor_admin.apps.cms.ai.registry import get_endpoints

    eps = get_endpoints(capability)
    if not eps:
        raise LLMNotConfiguredError(
            f"能力「{capability}」尚未配置：请在后台 AI 设置里绑定服务商与模型"
        )

    for idx, ep in enumerate(eps):
        client = _client_for(capability, ep)
        try:
            return await call(client)
        except LLMTransientError as exc:
            if idx >= len(eps) - 1:
                raise
            logger.warning(
                "llm.failover",
                capability=capability,
                label=label or capability,
                provider=ep.provider_name or ep.provider_slug,
                model=ep.model,
                tried=idx + 1,
                total=len(eps),
                error=str(exc)[:200],
            )
    raise LLMError(f"能力「{capability}」所有上游都失败")


def get_llm() -> LLMClient:
    """取对话能力客户端（保留旧签名，大量既有代码直接调用）。

    有后台/环境变量配置时走 get_llm_for("chat")；全都没有时仍返回一个
    按 .env 构造的实例，让调用方在真正发请求时收到明确的「未配置」错误，
    而不是在取值这一步就炸。
    """
    global _llm
    from cenkor_admin.apps.cms.ai.registry import get_endpoint

    if get_endpoint("chat") is not None:
        return get_llm_for("chat")

    if _llm is None:
        s = get_settings()
        _llm = LLMClient(
            base_url=getattr(s, "AI_BASE_URL", "https://api.openai.com/v1"),
            api_key=getattr(s, "AI_API_KEY", ""),
            chat_model=getattr(s, "AI_CHAT_MODEL", "gpt-4o-mini"),
            embed_model=getattr(s, "AI_EMBED_MODEL", "text-embedding-3-small"),
            provider=getattr(s, "AI_PROVIDER", "openai"),
            timeout=float(getattr(s, "AI_TIMEOUT_SECONDS", 60)),
            max_retries=int(getattr(s, "AI_MAX_RETRIES", 2)),
            temperature=float(getattr(s, "AI_TEMPERATURE", 0.3)),
            embed_base_url=getattr(s, "AI_EMBED_BASE_URL", "") or "",
            embed_api_key=getattr(s, "AI_EMBED_API_KEY", "") or "",
        )
    return _llm


def ai_enabled() -> bool:
    """是否有任一能力可用。后台配置或 .env 任一成立即为真。"""
    from cenkor_admin.apps.cms.ai.registry import available_capabilities

    if available_capabilities():
        return True
    # registry 还没预热（例如启动早期）时回退旧判断
    s = get_settings()
    return bool(getattr(s, "AI_ENABLED", False)) and bool(getattr(s, "AI_API_KEY", ""))


async def close_llm() -> None:
    """应用关闭时释放全部连接池。"""
    global _llm
    if _llm is not None:
        await _llm.aclose()
        _llm = None
    for key in list(_cap_clients):
        client = _cap_clients.pop(key)
        await client.aclose()
