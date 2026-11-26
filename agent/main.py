"""FastAPI 入口。启动：uvicorn agent.main:app --reload --port 8000"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .config import settings
from .guardrails import detect_prompt_injection
from .llm import get_llm
from .loop import run_agent
from .tools import ToolExecutor
from .trace import Trace

app = FastAPI(title="Data Agent Starter", version="0.1.0")
_executor = ToolExecutor()
_pending: dict[str, dict] = {}
_traces: dict[str, Trace] = {}  # run_id -> Trace，供 /feedback 把 score 挂回同一次 trace


class AskRequest(BaseModel):
    question: str
    impl: str | None = None


class ApproveRequest(BaseModel):
    run_id: str
    approved: bool = True


class FeedbackRequest(BaseModel):
    run_id: str
    rating: float
    comment: str = ""


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "llm_mode": settings.llm_mode,
            "impl": settings.agent_impl, "max_steps": settings.max_steps}


@app.post("/ask")
def ask(req: AskRequest) -> dict:
    impl = req.impl or settings.agent_impl
    trace = Trace()
    result = _run(req.question, impl, trace)
    _traces[result["run_id"]] = trace
    if len(_traces) > 1000:  # 教学进程内注册表，留最近 1000 条即可
        _traces.pop(next(iter(_traces)))
    if any(e["result"].get("status") == "NEEDS_APPROVAL"
           for e in result.get("tool_events", [])):
        _pending[result["run_id"]] = result
        result["status"] = "WAITING_APPROVAL"
    return result


@app.post("/approve")
def approve(req: ApproveRequest) -> dict:
    pending = _pending.pop(req.run_id, None)
    if pending is None:
        raise HTTPException(status_code=404, detail="没有待审批的运行")
    if not req.approved:
        return {"run_id": req.run_id, "status": "REJECTED"}
    # TODO(关卡 7): 不要重新跑一遍整个任务。用 checkpointer 从断点恢复，
    # 只重放被审批的那一次工具调用，并验证幂等键确实生效。
    return {"run_id": req.run_id, "status": "APPROVED_STUB",
            "note": "这是占位实现，关卡 7 要换成真正的状态恢复"}


@app.post("/feedback")
def feedback(req: FeedbackRequest) -> dict:
    trace = _traces.pop(req.run_id, None)
    if trace is None:
        raise HTTPException(status_code=404, detail="没有找到对应的 run_id")
    record = trace.feedback(req.rating, req.comment)
    return {"run_id": req.run_id, "span": record["span"], "rating": record["rating"]}


@app.get("/traces")
def traces(limit: int = 30) -> list[dict]:
    path = Path(settings.trace_path)
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(line) for line in lines]


def _run(question: str, impl: str, trace: Trace) -> dict:
    if detect_prompt_injection(question):
        trace.span("guardrail", event="prompt_injection_blocked", blocked=True)
        return {"answer": "请求中包含疑似注入指令，已拒绝执行。",
                "blocked": True, "tool_events": [], **trace.summary()}
    llm = get_llm()
    if impl == "graph":
        from .graph import run_agent_graph
        return run_agent_graph(question, llm, _executor, trace)
    return run_agent(question, llm, _executor, trace)
