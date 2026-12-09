"""AI 能力轮换：排序、失败转移边界、路径覆盖的单测。

守三件事：
1. priority 小的永远先试，weight 只在同档位内分摊（别把权重当优先级用）
2. 只有「换一家可能好」的错误才换下一家：401/400 换过去也只是把配置错误
   藏起来，必须原地报错
3. 天翼这类非标准路径靠服务商覆盖表达，缺省不能被改坏
"""

from __future__ import annotations

import asyncio
import random

import pytest
from fastapi import HTTPException

from cenkor_admin.apps.cms.ai import admin_router, registry
from cenkor_admin.core import llm
from cenkor_admin.core.llm import (
    LLMClient,
    LLMError,
    LLMTransientError,
    LLMUnsupportedError,
    call_with_failover,
)


def _ep(model: str, *, priority: int = 100, weight: int = 1, provider_id: int = 1):
    return registry.Endpoint(
        capability="vision",
        base_url=f"https://{model}.example",
        model=model,
        provider_id=provider_id,
        priority=priority,
        weight=weight,
    )


def test_weighted_order_priority_wins_over_weight() -> None:
    """低优先级的重权重不能挤到高优先级前面。"""
    random.seed(7)
    eps = [
        _ep("main", priority=100, weight=100, provider_id=1),
        _ep("spare", priority=50, weight=1, provider_id=2),
    ]
    for _ in range(200):
        assert registry._weighted_order(eps)[0].model == "spare"


def test_weighted_order_shares_within_same_priority() -> None:
    """同档位按权重分摊：3:1 的权重下重的那家应该明显多拿第一。"""
    random.seed(11)
    eps = [
        _ep("light", priority=100, weight=1, provider_id=1),
        _ep("heavy", priority=100, weight=3, provider_id=2),
    ]
    first = {"light": 0, "heavy": 0}
    for _ in range(2000):
        first[registry._weighted_order(eps)[0].model] += 1
    assert first["heavy"] > first["light"] * 2
    # 两边都还能被抽到，不是退化成一个
    assert first["light"] > 200


def test_norm_paths() -> None:
    assert admin_router._norm_paths(None) is None
    assert admin_router._norm_paths({}) is None
    assert admin_router._norm_paths({"chat": "/aipaas/x/completions"}) == {
        "chat": "/aipaas/x/completions"
    }
    # 拼错的键必须报错：静默存下等于让人以为配置生效了
    with pytest.raises(HTTPException):
        admin_router._norm_paths({"vison": "/x"})
    with pytest.raises(HTTPException):
        admin_router._norm_paths({"chat": "aipaas/x"})


def test_client_path_override() -> None:
    c = LLMClient(
        base_url="https://api-maas.teleai.com.cn",
        api_key="k",
        chat_model="TeleAI/TeleMM",
        embed_model="",
        paths={"chat": "/aipaas/mllm/v1/telemm30b/completions"},
    )
    assert c._path("chat", "/chat/completions") == "/aipaas/mllm/v1/telemm30b/completions"
    # 没覆盖的能力保持默认
    assert c._path("image", "/images/generations") == "/images/generations"


def test_failover_moves_on_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [_ep("a", provider_id=1), _ep("b", provider_id=2)]
    monkeypatch.setattr(registry, "get_endpoints", lambda cap: eps)
    monkeypatch.setattr(llm, "_client_for", lambda cap, ep: ep)

    async def call(client):
        if client.model == "a":
            raise LLMTransientError("HTTP 503")
        return f"ok:{client.model}"

    assert asyncio.run(call_with_failover("vision", call)) == "ok:b"


@pytest.mark.parametrize("exc", [LLMError("HTTP 401"), LLMUnsupportedError("HTTP 400")])
def test_failover_stops_on_config_error(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    """鉴权/参数错不换下一家：换过去也是同样失败，还会掩盖真实原因。"""
    eps = [_ep("a", provider_id=1), _ep("b", provider_id=2)]
    monkeypatch.setattr(registry, "get_endpoints", lambda cap: eps)
    monkeypatch.setattr(llm, "_client_for", lambda cap, ep: ep)
    tried: list[str] = []

    async def call(client):
        tried.append(client.model)
        raise exc

    with pytest.raises(LLMError):
        asyncio.run(call_with_failover("vision", call))
    assert tried == ["a"]


def test_failover_exhausts_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    eps = [_ep("a", provider_id=1), _ep("b", provider_id=2)]
    monkeypatch.setattr(registry, "get_endpoints", lambda cap: eps)
    monkeypatch.setattr(llm, "_client_for", lambda cap, ep: ep)
    tried: list[str] = []

    async def call(client):
        tried.append(client.model)
        raise LLMTransientError("timeout")

    with pytest.raises(LLMTransientError):
        asyncio.run(call_with_failover("vision", call))
    assert tried == ["a", "b"]


def test_vision_thinking_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """thinking=false 要真的下发 chat_template_kwargs；没设就不带这个字段。"""
    seen: dict = {}

    async def fake_post(path, payload, **kw):
        seen["path"] = path
        seen["payload"] = payload
        return {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "model": "TeleAI/TeleMM",
            "usage": {},
        }

    def build(thinking):
        c = LLMClient(
            base_url="https://api-maas.teleai.com.cn",
            api_key="k",
            chat_model="TeleAI/TeleMM",
            embed_model="",
            paths={"chat": "/aipaas/mllm/v1/telemm30b/completions"},
            vision_params={"thinking": thinking} if thinking is not None else None,
        )
        monkeypatch.setattr(c, "_post", fake_post)
        return c

    asyncio.run(build(False).vision_chat("看图", ["data:image/png;base64,AA"]))
    assert seen["path"] == "/aipaas/mllm/v1/telemm30b/completions"
    assert seen["payload"]["chat_template_kwargs"] == {"enable_thinking": False}

    asyncio.run(build(None).vision_chat("看图", ["data:image/png;base64,AA"]))
    assert "chat_template_kwargs" not in seen["payload"]
