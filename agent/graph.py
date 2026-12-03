"""LangGraph 版本（AGENT_IMPL=graph），对应 PLAN.md 关卡 8~10。

与手写 loop 的差异：状态显式、可持久化、条件边可视、能在节点前插入审批断点。
这里给的是可运行的最小图，进阶改造留作关卡，不要照抄当成自己的实现。

关卡 7：call_tools 命中 NEEDS_APPROVAL 时抛 ApprovalRequired，由外层把
LangGraph 的 State 快照翻成与 loop 同构的 checkpoint；恢复时复用同一套
`hitl.prepare`（重放一次审批调用）后，从补齐 tool 响应的 messages 继续 invoke。
"""
from __future__ import annotations

import json
import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import hitl
from .cache import SemanticAnswerCache, cache_for, cached_result
from .checkpoint import CheckpointStore
from .config import settings
from .guardrails import GuardrailViolation, detect_prompt_injection
from .loop import SYSTEM_PROMPT
from .memory import MemoryContext, context_span_fields
from .trace import Trace


class State(TypedDict):
    messages: Annotated[list[dict[str, Any]], operator.add]
    steps: int
    tokens: int
    llm_calls: int
    tool_events: Annotated[list[dict[str, Any]], operator.add]


def _to_call(raw: dict[str, Any]) -> dict[str, Any]:
    """把 OpenAI 格式的 tool_call 转成 loop / checkpoint 通用的结构。"""
    fn = raw.get("function", {})
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}
    return {"id": raw.get("id", ""), "name": fn.get("name", ""), "args": args}


def build_graph(llm, executor, trace: Trace, *, store: CheckpointStore | None = None,
                memory: MemoryContext | None = None):
    def call_model(state: State) -> dict[str, Any]:
        started = time.perf_counter()
        if memory is None:
            prompt = state["messages"]
        else:
            # 关卡 9：State 里的完整 messages 不动，只把预算内视图交给模型。
            view = memory.build(state["messages"])
            trace.span("context", impl="graph", **context_span_fields(view.report))
            prompt = view.messages
        resp = llm.complete(prompt)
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
        if getattr(resp, "reasoning_content", ""):
            msg["reasoning_content"] = resp.reasoning_content
        trace.span("llm", impl="graph", input_tokens=resp.input_tokens,
                   output_tokens=resp.output_tokens,
                   tool_calls=[c["name"] for c in resp.tool_calls],
                   model=getattr(resp, "model", ""),
                   latency_ms=llm_latency_ms)
        return {
            "messages": [msg],
            "steps": state["steps"] + 1,
            "tokens": state["tokens"] + resp.input_tokens + resp.output_tokens,
            "llm_calls": state.get("llm_calls", 0) + 1,
            "tool_events": [],
        }

    def call_tools(state: State) -> dict[str, Any]:
        last = state["messages"][-1]
        out_msgs: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        raw_calls = last.get("tool_calls", [])
        for idx, raw in enumerate(raw_calls):
            call = _to_call(raw)
            try:
                result = executor.execute(call["name"], call["args"], trace=trace,
                                          idempotency_key=call.get("id"))
            except GuardrailViolation as exc:
                # 与手写 loop 同文案：错误作为 observation 回灌，模型才能自纠。
                result = {"status": "ERROR", "error": f"护栏拦截：{exc}"}
            except json.JSONDecodeError as exc:
                result = {"status": "ERROR", "error": str(exc)}
            if result.get("status") == "NEEDS_APPROVAL" and store is not None:
                # 节点不能自己返回「半个状态」：交给外层统一落 checkpoint。
                raise hitl.ApprovalRequired(
                    messages=state["messages"] + out_msgs,
                    tool_events=state["tool_events"] + events
                    + [hitl.event(call, result, approval_required=True)],
                    counters={
                        "steps": state["steps"],
                        "tokens": state["tokens"],
                        "llm_calls": state.get("llm_calls", 0),
                        "tool_calls": [e["name"] for e in state["tool_events"] + events],
                    },
                    pending_call=call,
                    remaining_calls=[_to_call(r) for r in raw_calls[idx + 1:]],
                    approval_result=result,
                )
            events.append(hitl.event(call, result))
            out_msgs.append(hitl.tool_message(call, result))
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
    # 扩展项：LangGraph 内置 checkpointer + interrupt_before，与关卡 7 手写 checkpoint 状态机的取舍对比。
    # 由上面的 memory 视图实现；这里仍保持手写断点，避免两套状态机混用。
    return builder.compile()


def run_agent_graph(question: str, llm, executor, trace: Trace | None = None, *,
                    store: CheckpointStore | None = None,
                    memory: MemoryContext | None = None,
                    answer_cache: SemanticAnswerCache | None = None):
    trace = trace or Trace()
    # 护栏必须与手写 loop 一致：切换实现不能悄悄少一层防护。
    if detect_prompt_injection(question):
        trace.span("guardrail", event="prompt_injection_blocked", blocked=True)
        return {"answer": "请求中包含疑似注入指令，已拒绝执行。",
                "blocked": True, "tool_events": [], "steps": 0,
                "tokens": 0, **trace.summary()}
    trace.span("guardrail", event="prompt_injection_check", blocked=False)
    trace.span("run_start", question=question, impl="graph")
    cache = cache_for(answer_cache, memory)
    if cache is not None:
        hit = cache.lookup([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ])
        if hit is not None:
            return cached_result(hit, trace, impl="graph")

    graph = build_graph(llm, executor, trace, store=store, memory=memory)
    initial: State = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ],
        "steps": 0,
        "tokens": 0,
        "llm_calls": 0,
        "tool_events": [],
    }
    try:
        final = graph.invoke(initial)
    except hitl.ApprovalRequired as exc:
        if store is None:  # 没有 checkpointer 时不该抛审批异常，直接暴露 bug
            raise
        return hitl.pause(
            store, run_id=trace.run_id, question=question, impl="graph",
            messages=exc.messages, tool_events=exc.tool_events,
            counters=exc.counters, pending_call=exc.pending_call,
            remaining_calls=exc.remaining_calls, trace=trace,
            approval_result=exc.approval_result,
            memory=memory.identifiers() if memory else None,
        )
    # TODO(关卡 10): 增加 plan 节点，实现 Plan-and-Execute，
    # 并在同一 golden set 上与 ReAct 做任务成功率 / 平均步数对比。
    answer = final["messages"][-1].get("content", "")
    if cache is not None:
        cache.store([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ], answer)
    trace.span("final", answer=answer, latency_ms=trace.elapsed_ms())
    # 关卡 8：与 loop 保持同一响应契约；断点恢复路径的 counters 也用 tool_events 汇总。
    counters = {
        "steps": final["steps"],
        "tokens": final["tokens"],
        "tool_calls": [e["name"] for e in final["tool_events"]],
        "llm_calls": final["llm_calls"],
    }
    return {
        "answer": answer,
        "tool_events": final["tool_events"],
        "steps": final["steps"],
        "tokens": final["tokens"],
        "counters": counters,
        **trace.summary(),
    }


def continue_from_checkpoint(plan: hitl.ResumePlan, llm, executor, *,
                             memory: MemoryContext | None = None) -> dict[str, Any]:
    """关卡 7：graph 的断点续跑入口，由 hitl.resume_run 调用。"""
    graph = build_graph(llm, executor, plan.trace, store=plan.store, memory=memory)
    initial: State = {
        "messages": list(plan.messages),
        "steps": plan.counters["steps"],
        "tokens": plan.counters["tokens"],
        "llm_calls": plan.counters["llm_calls"],
        "tool_events": list(plan.tool_events),
    }
    try:
        final = graph.invoke(initial)
    except hitl.ApprovalRequired as exc:
        return hitl.pause(
            plan.store, run_id=plan.checkpoint["run_id"],
            question=plan.checkpoint["question"], impl="graph",
            messages=exc.messages, tool_events=exc.tool_events,
            counters=exc.counters, pending_call=exc.pending_call,
            remaining_calls=exc.remaining_calls, trace=plan.trace,
            approval_result=exc.approval_result, paused_from_resume=True,
            memory=memory.identifiers() if memory else None,
        )
    answer = final["messages"][-1].get("content", "")
    plan.trace.span("final", answer=answer, latency_ms=plan.trace.elapsed_ms())
    # tool_events 是 operator.add 聚合的：只把恢复后新增的事件计入计数器，
    # 避免把暂停时那条 NEEDS_APPROVAL 误算成一次真实工具调用。
    new_events = final["tool_events"][len(plan.tool_events):]
    counters = {
        "steps": final["steps"],
        "tokens": final["tokens"],
        "llm_calls": final["llm_calls"],
        "tool_calls": list(plan.counters["tool_calls"]) + [e["name"] for e in new_events],
    }
    return {
        "answer": answer,
        "tool_events": final["tool_events"],
        "steps": final["steps"],
        "tokens": final["tokens"],
        "counters": counters,
        **plan.replay,
        **plan.trace.summary(),
    }
