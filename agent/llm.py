"""模型适配层。mock 模式零成本跑通全链路，api 模式接任意 OpenAI 兼容端点。

设计要点：模型只产出结构化的 tool_call，执行权永远留在应用层。
换模型只需改环境变量，业务代码不动 —— 这是面试常问的「模型无关适配层」。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import settings
from .tools import TOOL_SCHEMAS


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class LLM(Protocol):
    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse: ...


class MockLLM:
    """按固定轨迹回放，不需要 API key。

    用 messages 里已有多少条 tool 结果判断阶段，保持无状态，可跨请求复用。
    TODO(关卡 3): 改成可配置的多轨迹脚本，覆盖工具报错后重试、审批分支、
    步数耗尽等场景，用于在没有真实模型时跑通全部评测用例。
    """

    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        tool_turns = sum(1 for m in messages if m.get("role") == "tool")
        if tool_turns == 0:
            return LLMResponse(
                tool_calls=[{
                    "id": "call_1",
                    "name": "query_sql",
                    "args": {
                        "sql": "SELECT region, SUM(amount) AS total FROM sales "
                               "GROUP BY region ORDER BY total DESC"
                    },
                }],
                input_tokens=320,
                output_tokens=48,
            )
        return LLMResponse(
            content="按区域汇总：华东 320000 元，华南 215000 元，华北 180000 元。"
                    "数据源为 sales 表，口径为 amount 求和；未做心算，数值来自 query_sql 返回结果。",
            input_tokens=410,
            output_tokens=72,
        )


class ApiLLM:
    """接 DeepSeek / Qwen / GLM 等任意 OpenAI 兼容端点。"""

    def __init__(self) -> None:
        if not settings.api_key:
            raise RuntimeError("LLM_MODE=api 需要先设置 LLM_API_KEY")
        from openai import OpenAI
        self._client = OpenAI(api_key=settings.api_key, base_url=settings.base_url)

    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        resp = self._client.chat.completions.create(
            model=settings.model,
            messages=messages,
            tools=[{"type": "function", "function": s} for s in TOOL_SCHEMAS],
            tool_choice="auto",
            temperature=0,
        )
        msg = resp.choices[0].message
        calls = [
            {
                "id": tc.id,
                "name": tc.function.name,
                "args": json.loads(tc.function.arguments),
            }
            for tc in (msg.tool_calls or [])
        ]
        usage = resp.usage
        return LLMResponse(
            content=msg.content or "",
            tool_calls=calls,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
        )


def get_llm() -> LLM:
    return ApiLLM() if settings.llm_mode == "api" else MockLLM()
