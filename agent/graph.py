"""LangGraph 版本（AGENT_IMPL=graph），对应 PLAN.md 关卡 8~10。

与手写 loop 的差异：状态显式、可持久化、条件边可视、能在节点前插入审批断点。
这里给的是可运行的最小图，进阶改造留作关卡，不要照抄当成自己的实现。
"""
from __future__ import annotations

import json
import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .config import settings
from .guardrails import GuardrailViolation, detect_prompt_injection
from .loop import SYSTEM_PROMPT
from .trace import Trace


class State(TypedDict):
    messages: Annotated[list[dict[str, Any]], operator.add]
    steps: int
    tokens: int
    tool_events: Annotated[list[dict[str, Any]], operator.add]


def build_graph(llm, executor, trace: Trace):
    def call_model(state: State) -> dict[str, Any]:
        started = time.perf_counter()
        resp = llm.complete(state["messages"])
        llm_latency_ms = round((time.perf_counter() - started) * 1000, 2)
        if resp.tool_calls:
            msg = {
                "role": "assistant",
                "content": resp.content,
                "tool_calls": [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {
                            "name": c["name"],
                            "arguments": json.dumps(c["args"], ensure_ascii=False),
                        },
                    }
                    for c in resp.tool_calls
                ],
            }
        else:
            msg = {"role": "assistant", "content": resp.content}
        trace.span("llm", impl="graph", input_tokens=resp.input_tokens,
                   output_tokens=resp.output_tokens,
                   tool_calls=[c["name"] for c in resp.tool_calls],
                   latency_ms=llm_latency_ms)
        return {
            "messages": [msg],
            "steps": state["steps"] + 1,
            "tokens": state["tokens"] + resp.input_tokens + resp.output_tokens,
            "tool_events": [],
        }

    def call_tools(state: State) -> dict[str, Any]:
        last = state["messages"][-1]
        out_msgs: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        for call in last.get("tool_calls", []):
            fn = call["function"]
            try:
                args = json.loads(fn["arguments"])
                result = executor.execute(fn["name"], args, trace=trace,
                                          idempotency_key=call["id"])
            except (GuardrailViolation, json.JSONDecodeError) as exc:
                result = {"status": "ERROR", "error": str(exc)}
            events.append({"name": fn["name"], "result": result})
            out_msgs.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "content": json.dumps(result, ensure_ascii=False),
            })
        return {"messages": out_msgs, "tool_events": events}

    def route(state: State) -> str:
        last = state["messages"][-1]
        if state["steps"] >= settings.max_steps:
            return "end"
        return "tools" if last.get("tool_calls") else "end"

    builder = StateGraph(State)
    builder.add_node("call_model", call_model)
    builder.add_node("call_tools", call_tools)
    builder.add_edge(START, "call_model")
    builder.add_conditional_edges("call_model", route,
                                  {"tools": "call_tools", "end": END})
    builder.add_edge("call_tools", "call_model")
    # TODO(关卡 9): 用 checkpointer + interrupt_before 实现真正的 HITL 审批。
    return builder.compile()


def run_agent_graph(question: str, llm, executor, trace: Trace | None = None):
    trace = trace or Trace()
    # 护栏必须与手写 loop 一致：切换实现不能悄悄少一层防护。
    if detect_prompt_injection(question):
        trace.span("guardrail", event="prompt_injection_blocked", blocked=True)
        return {"answer": "请求中包含疑似注入指令，已拒绝执行。",
                "blocked": True, "tool_events": [], "steps": 0,
                "tokens": 0, **trace.summary()}
    trace.span("guardrail", event="prompt_injection_check", blocked=False)
    trace.span("run_start", question=question, impl="graph")
    graph = build_graph(llm, executor, trace)
    initial: State = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ],
        "steps": 0,
        "tokens": 0,
        "tool_events": [],
    }
    final = graph.invoke(initial)
    # TODO(关卡 10): 增加 plan 节点，实现 Plan-and-Execute，
    # 并在同一 golden set 上与 ReAct 做任务成功率 / 平均步数对比。
    answer = final["messages"][-1].get("content", "")
    trace.span("final", answer=answer, latency_ms=trace.elapsed_ms())
    return {
        "answer": answer,
        "tool_events": final["tool_events"],
        "steps": final["steps"],
        "tokens": final["tokens"],
        **trace.summary(),
    }
