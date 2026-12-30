"""大模型 API 封装（OpenAI 兼容协议）+ 成本计量。

成本控制的三道闸门都在这个文件里：
1. max_tokens 限制单次输出长度（不让模型写长游记）；
2. 每日 token 预算，超出后抛 LLMUnavailable，由上层降级到本地规则模式；
3. 每次调用都记账（token、金额）写入 usage_log，前端可实时看到花了多少钱。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from . import db
from .config import settings


class LLMUnavailable(Exception):
    """未配置密钥 / 预算用尽 / 网络失败，上层据此降级。"""


def _estimate_tokens(text: str) -> int:
    """粗略估算：中文约 1 字 ≈ 1 token，英文约 4 字符 ≈ 1 token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return int(cjk + (len(text) - cjk) / 4) + 1


async def chat(
    messages: list[dict],
    user_id: str = "demo",
    tools: list[dict] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> dict:
    """调用一次 /chat/completions，返回统一结构并记账。"""
    if not settings.api_ready:
        raise LLMUnavailable("未配置 LLM_API_KEY")

    used = db.today_tokens(user_id)
    if used >= settings.daily_token_budget:
        raise LLMUnavailable(
            f"今日 token 用量 {used} 已超过预算 {settings.daily_token_budget}，已自动停止调用"
        )

    payload: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": settings.llm_temperature if temperature is None else temperature,
        "max_tokens": max_tokens or settings.max_output_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if settings.enable_thinking is not None:
        payload["enable_thinking"] = settings.enable_thinking

    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=settings.llm_timeout) as client:
            resp = await client.post(
                f"{settings.llm_base_url}/chat/completions", headers=headers, json=payload
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:300]
        raise LLMUnavailable(f"大模型接口返回 {exc.response.status_code}：{detail}") from exc
    except Exception as exc:  # 网络超时等
        raise LLMUnavailable(f"大模型接口调用失败：{exc}") from exc

    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or _estimate_tokens(json.dumps(messages, ensure_ascii=False)))
    completion_tokens = int(usage.get("completion_tokens") or 0)
    if not completion_tokens:
        msg_text = ""
        try:
            msg_text = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError):
            pass
        completion_tokens = _estimate_tokens(msg_text)

    cost = settings.cost(prompt_tokens, completion_tokens)
    db.log_usage(user_id, settings.llm_model, "api", prompt_tokens, completion_tokens, cost)

    message = (data.get("choices") or [{}])[0].get("message", {}) or {}
    return {
        "message": message,
        "content": message.get("content") or "",
        "tool_calls": message.get("tool_calls") or [],
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost": cost,
        "raw": data,
    }