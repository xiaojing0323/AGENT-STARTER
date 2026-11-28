"""关卡 7：HITL 审批编排（暂停 → 落 checkpoint → 断点恢复 → 只重放一次）。

这是 loop 与 graph 两种实现共用的编排层，刻意不依赖 LangGraph，
这样关卡 7 可以先把手写循环的状态机讲清楚；内置 checkpointer 的对比留作扩展。

断点里存的是「能精确恢复到调用现场的最小状态」：
messages（含尚未补齐 tool 响应的 assistant tool_calls）、tool_events、预算计数器、
pending_call（含被复用为幂等键的 id）、remaining_calls、trace 的 run_id / 时间轴。

恢复时**不重新跑一遍任务**：不重放 LLM 的历史决策、不重放之前已成功的工具，
只带 `approved=True` 与原 `idempotency_key` 重放被审批的那一次调用，
把结果补成 `role=tool` 消息后继续驱动循环。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .checkpoint import (
    COMPLETED,
    FAILED,
    RESUMING,
    VERSION,
    WAITING,
    CheckpointStore,
)
from .config import settings
from .guardrails import Budget, GuardrailViolation
from .trace import Trace


def _utcnow() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def tool_message(call: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """工具结果回灌；tool_call_id 必须与发起调用的 id 一致。"""
    return {
        "role": "tool",
        "tool_call_id": call.get("id", ""),
        "content": json.dumps(result, ensure_ascii=False),
    }


def event(call: dict[str, Any], result: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"name": call["name"], "result": result, **extra}


def counters_from_budget(budget: Budget, llm_calls: int) -> dict[str, Any]:
    return {
        "steps": budget.steps,
        "tokens": budget.tokens,
        "tool_calls": list(budget.tool_calls),
        "llm_calls": llm_calls,
    }


def _normalize_counters(raw: Any) -> dict[str, Any]:
    raw = raw or {}
    return {
        "steps": int(raw.get("steps", 0)),
        "tokens": int(raw.get("tokens", 0)),
        "tool_calls": list(raw.get("tool_calls") or []),
        "llm_calls": int(raw.get("llm_calls", 0)),
    }


class ApprovalRequired(Exception):
    """graph 的 call_tools 节点命中写操作时，把现场交给外层保存 checkpoint。"""

    def __init__(self, *, messages: list[dict[str, Any]],
                 tool_events: list[dict[str, Any]], counters: dict[str, Any],
                 pending_call: dict[str, Any],
                 remaining_calls: list[dict[str, Any]],
                 approval_result: dict[str, Any]) -> None:
        super().__init__(f"工具 {pending_call.get('name')} 需要人工审批")
        self.messages = messages
        self.tool_events = tool_events
        self.counters = counters
        self.pending_call = pending_call
        self.remaining_calls = remaining_calls
        self.approval_result = approval_result


def pause(
    store: CheckpointStore, *,
    run_id: str,
    question: str,
    impl: str,
    messages: list[dict[str, Any]],
    tool_events: list[dict[str, Any]],
    counters: dict[str, Any],
    pending_call: dict[str, Any],
    remaining_calls: list[dict[str, Any]],
    trace: Trace,
    approval_result: dict[str, Any],
    paused_from_resume: bool = False,
    memory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把审批断点原子落盘，并返回一个明确的 WAITING_APPROVAL 响应。"""
    previous = store.load(run_id) or {}
    record: dict[str, Any] = {
        **previous,
        "version": VERSION,
        "run_id": run_id,
        "status": WAITING,
        "question": question,
        "impl": impl,
        "messages": messages,
        "tool_events": tool_events,
        "counters": _normalize_counters(counters),
        "pending_call": pending_call,
        "remaining_calls": remaining_calls,
        "approval_result": approval_result,
        "trace_path": trace.path,
        "trace_elapsed_ms": trace.elapsed_ms(),
        "created_at": previous.get("created_at") or _utcnow(),
        "decision": None,
        "decision_at": None,
        "executed_result": None,
        "idempotency_key": None,
        "result": None,
    }
    # 关卡 9：只存重建所需标识；同一 run 多次暂停时沿用 previous 里的值。
    if memory is not None:
        record["memory"] = memory
    store.save(record)
    trace.span(
        "run_paused",
        tool=pending_call.get("name"),
        call_id=pending_call.get("id"),
        status=WAITING,
        checkpoint=str(store.path_of(run_id)),
        remaining_calls=len(remaining_calls),
    )
    return {
        "status": WAITING,
        "answer": (f"工具 {pending_call.get('name')} 属于不可逆写操作，已暂停等待人工审批"
                   f"（run_id={run_id}）；审批前不会产生任何副作用。"),
        "run_id": run_id,
        "pending_tool": pending_call,
        "checkpoint_path": str(store.path_of(run_id)),
        "tool_events": tool_events,
        "steps": record["counters"]["steps"],
        "counters": record["counters"],
        "resumed": paused_from_resume,
        **trace.summary(),
    }


@dataclass
class ResumePlan:
    """恢复后交给具体 Agent 实现继续驱动的完整现场。"""

    checkpoint: dict[str, Any]
    trace: Trace
    messages: list[dict[str, Any]]
    tool_events: list[dict[str, Any]]
    counters: dict[str, Any]
    replay: dict[str, Any]
    store: CheckpointStore
    paused: dict[str, Any] | None = None


def _resume_trace(cp: dict[str, Any]) -> Trace:
    # 同一个 run_id + 同一条时间轴：审批前后的 span 属于一次用户请求。
    return Trace(
        run_id=cp["run_id"],
        path=cp.get("trace_path") or settings.trace_path,
        elapsed_offset_ms=float(cp.get("trace_elapsed_ms") or 0),
    )


def _replay_approved_call(store: CheckpointStore, cp: dict[str, Any], executor,
                          trace: Trace, call: dict[str, Any],
                          key: str) -> tuple[dict[str, Any], bool]:
    """只重放被审批的那次调用；两阶段提交防止「执行成功但 checkpoint 没记上」。

    1. 若 checkpoint 已有 executed_result（抢占 / 进程重启后恢复），直接复用，绝不再执行；
    2. 否则带原 idempotency_key 执行，先把结果写回 checkpoint，再继续后续步骤。
    """
    executed = cp.get("executed_result")
    if isinstance(executed, dict):
        result = {**executed, "cached": True, "replay_source": "checkpoint"}
        return result, True

    try:
        result = executor.execute(call["name"], call["args"], trace=trace,
                                  approved=True, idempotency_key=key)
    except GuardrailViolation as exc:
        # 审批通过仍可能被沙箱 / 参数校验拦下，按 observation 处理，不让 /approve 变 500。
        result = {"status": "ERROR", "error": f"护栏拦截：{exc}"}
    store.mark(cp["run_id"], RESUMING, executed_result=result, idempotency_key=key)
    return result, bool(result.get("cached", False))


def prepare(store: CheckpointStore, run_id: str, *, approved: bool,
            executor, force: bool = False) -> ResumePlan | dict[str, Any]:
    """认领断点 + 重放审批调用 + 处理同一轮里剩余的工具调用。"""
    cp, decision = store.claim(run_id, approved=approved, force=force)
    trace = _resume_trace(cp)
    call = cp["pending_call"]
    key = call.get("id") or f"approved:{run_id}"

    if decision == "reject":
        trace.span("approval_rejected", tool=call.get("name"), call_id=key,
                   checkpoint=str(store.path_of(run_id)))
        return {
            "status": "REJECTED",
            "run_id": run_id,
            "answer": f"工具 {call.get('name')} 的审批被拒绝，未执行任何写操作。",
            "tool_events": cp["tool_events"],
            "checkpoint_path": str(store.path_of(run_id)),
            "_trace": trace,
            **trace.summary(),
        }

    result, hit = _replay_approved_call(store, cp, executor, trace, call, key)
    trace.span(
        "approval_resume",
        tool=call.get("name"),
        call_id=key,
        idempotency_key=key,
        idempotency_hit=hit,
        replay_source=result.get("replay_source", "executor"),
        replay_only=True,
        status=result.get("status"),
    )

    messages = list(cp["messages"]) + [tool_message(call, result)]
    tool_events = list(cp["tool_events"]) + [
        event(call, result, approved=True, replayed=True)
    ]
    counters = _normalize_counters(cp["counters"])
    counters["tool_calls"].append(call.get("name"))
    replay: dict[str, Any] = {
        "resumed": True,
        "replayed_tool": call.get("name"),
        "replayed_calls": 1,
        "idempotency_key": key,
        "idempotency_hit": hit,
        "replay_source": result.get("replay_source", "executor"),
        "llm_calls_before_pause": counters["llm_calls"],
    }

    # 同一轮里排在审批调用之后的只读工具：暂停时没执行，恢复后接着执行。
    # 若又遇到写操作，就再落一个断点，等下一次 /approve（支持串行多次审批）。
    remaining = list(cp.get("remaining_calls") or [])
    paused: dict[str, Any] | None = None
    for idx, rem in enumerate(remaining):
        try:
            rem_result = executor.execute(rem["name"], rem["args"], trace=trace,
                                          idempotency_key=rem.get("id"))
        except GuardrailViolation as exc:
            rem_result = {"status": "ERROR", "error": f"护栏拦截：{exc}"}
        if rem_result.get("status") == "NEEDS_APPROVAL":
            tool_events.append(event(rem, rem_result, approval_required=True))
            paused = pause(
                store, run_id=run_id, question=cp["question"], impl=cp["impl"],
                messages=messages, tool_events=tool_events, counters=counters,
                pending_call=rem, remaining_calls=remaining[idx + 1:],
                trace=trace, approval_result=rem_result, paused_from_resume=True,
                memory=cp.get("memory"),
            )
            break
        messages.append(tool_message(rem, rem_result))
        tool_events.append(event(rem, rem_result))
        counters["tool_calls"].append(rem["name"])

    return ResumePlan(checkpoint=cp, trace=trace, messages=messages,
                      tool_events=tool_events, counters=counters, replay=replay,
                      store=store, paused=paused)


def finish(store: CheckpointStore, run_id: str, result: dict[str, Any]) -> dict[str, Any]:
    counters = result.get("counters") or {}
    before = int(result.get("llm_calls_before_pause", 0))
    result = {
        **result,
        "status": COMPLETED,
        "llm_calls_after_resume": int(counters.get("llm_calls", 0)) - before,
    }
    keys = ("answer", "status", "steps", "tokens", "counters", "tool_events",
            "resumed", "replayed_tool", "replayed_calls", "idempotency_key",
            "idempotency_hit", "replay_source", "llm_calls_before_pause",
            "llm_calls_after_resume", "error")
    store.mark(run_id, COMPLETED,
               result={k: result[k] for k in keys if k in result},
               completed_at=_utcnow())
    return result


def resume_run(run_id: str, *, approved: bool, store: CheckpointStore,
               executor, llm_factory=None, llm=None,
               memory_factory=None, force: bool = False) -> dict[str, Any]:
    """`/approve` 的唯一入口：按断点里的 impl 分派到 loop / graph 的续跑函数。"""
    prepared = prepare(store, run_id, approved=approved, executor=executor, force=force)
    if isinstance(prepared, dict):  # 审批被拒绝
        return prepared
    plan = prepared
    if plan.paused is not None:  # 同一轮里还有第二个写操作要审批
        return {**plan.replay, **plan.paused, "_trace": plan.trace}

    try:
        if plan.checkpoint.get("impl") == "graph":
            from .graph import continue_from_checkpoint
        else:
            from .loop import continue_from_checkpoint
        model = llm if llm is not None else (
            llm_factory() if llm_factory is not None else _default_llm()
        )
        # 关卡 9：按断点里的 session/user 标识重建同一份记忆，恢复后仍有预算视图。
        memory = (memory_factory(plan.checkpoint.get("memory"))
                  if memory_factory is not None else None)
        result = continue_from_checkpoint(plan, model, executor, memory=memory)
    except Exception as exc:
        store.mark(run_id, FAILED, error=str(exc))
        raise
    if result.get("status") == WAITING:
        return {**plan.replay, **result, "_trace": plan.trace}
    return {**finish(store, run_id, result), "_trace": plan.trace}


def _default_llm():
    from .llm import get_llm
    return get_llm()
