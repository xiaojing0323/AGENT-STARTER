"""FastAPI 入口。启动：uvicorn agent.main:app --reload --port 8000

关卡 7：`/approve` 不再是占位实现。它从 CheckpointStore 认领断点，
只重放被审批的那一次工具调用，再用同一个 run_id 续跑到最终答案。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .checkpoint import (
    CheckpointConflict,
    CheckpointError,
    CheckpointNotFound,
    CheckpointStore,
)
from .config import settings
from .guardrails import GuardrailViolation, detect_prompt_injection
from .hitl import resume_run
from .llm import get_llm
from .loop import run_agent
from .sandbox import resolve_whitelisted_path
from .tools import ToolExecutor
from .trace import Trace

WEB_DIR = Path(__file__).resolve().parents[1] / "web"

app = FastAPI(title="Data Agent Starter", version="0.1.0")
_executor = ToolExecutor()
_store = CheckpointStore()
_traces: dict[str, Trace] = {}  # run_id -> Trace，供 /feedback 把 score 挂回同一次 trace


class AskRequest(BaseModel):
    question: str
    impl: str | None = None


class ApproveRequest(BaseModel):
    run_id: str
    approved: bool = True
    force: bool = False  # 抢占中断：恢复租约到期后可重新认领断点


class FeedbackRequest(BaseModel):
    run_id: str
    rating: float
    comment: str = ""


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "llm_mode": settings.llm_mode,
            "impl": settings.agent_impl, "max_steps": settings.max_steps,
            "checkpoint_dir": str(_store.dir),
            "approval_lease_seconds": _store.lease_seconds}


@app.post("/ask")
def ask(req: AskRequest) -> dict:
    impl = req.impl or settings.agent_impl
    trace = Trace()
    result = _run(req.question, impl, trace)
    _traces[result["run_id"]] = trace
    if len(_traces) > 1000:  # 教学进程内注册表，留最近 1000 条即可
        _traces.pop(next(iter(_traces)))
    return result


@app.post("/approve")
def approve(req: ApproveRequest) -> dict:
    try:
        result = resume_run(
            req.run_id, approved=req.approved, store=_store, executor=_executor,
            llm_factory=get_llm, force=req.force,
        )
    except CheckpointNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CheckpointConflict, CheckpointError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # 恢复后沿用同一个 run_id 的 Trace，让 /feedback 挂回同一次请求。
    trace = result.pop("_trace", None)
    if trace is not None:
        _traces[req.run_id] = trace
    return result


@app.get("/pending")
def pending(limit: int = 50) -> list[dict]:
    """审批台：列出所有等待人工确认的断点。"""
    return [_store.summary(record) for record in _store.pending()[:limit]]


@app.get("/runs/{run_id}")
def run_status(run_id: str) -> dict:
    """查断点状态机，验收时用来确认审批前后 run_id 一致、状态已推进。"""
    try:
        record = _store.load(run_id)
    except CheckpointError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="没有找到对应的 run_id")
    return _store.summary(record)


@app.post("/feedback")
def feedback(req: FeedbackRequest) -> dict:
    trace = _traces.pop(req.run_id, None)
    if trace is None:
        raise HTTPException(status_code=404, detail="没有找到对应的 run_id")
    record = trace.feedback(req.rating, req.comment)
    return {"run_id": req.run_id, "span": record["span"], "rating": record["rating"]}


@app.get("/traces")
def traces(limit: int = 30, run_id: str | None = None) -> list[dict]:
    """按时间顺序返回 trace span；关卡 19 支持按 run_id 过滤，不传时行为与原来一致。"""
    path = Path(settings.trace_path)
    if not path.exists():
        return []
    records: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if run_id and record.get("run_id") != run_id:
            continue
        records.append(record)
    return records[-limit:]


def _run(question: str, impl: str, trace: Trace) -> dict:
    if detect_prompt_injection(question):
        trace.span("guardrail", event="prompt_injection_blocked", blocked=True)
        return {"answer": "请求中包含疑似注入指令，已拒绝执行。",
                "blocked": True, "tool_events": [], "tokens": 0, **trace.summary()}
    llm = get_llm()
    if impl == "graph":
        from .graph import run_agent_graph
        return run_agent_graph(question, llm, _executor, trace, store=_store)
    return run_agent(question, llm, _executor, trace, store=_store)


# 关卡 19：静态页必须注册在全部 API 路由之后。
# 不用 mount("/", html=True)：通配挂载会遮蔽 /ask、/approve、/health 等既有接口。
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    page = WEB_DIR / "index.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="web/index.html 不存在")
    return FileResponse(page)


# 页面已声明 SVG 图标；这两个路径仍是浏览器/部分设备会自动请求的兜底，返回 204 避免控制台 404。
@app.get("/favicon.ico", include_in_schema=False)
@app.get("/apple-touch-icon.png", include_in_schema=False)
def icon_placeholder() -> Response:
    return Response(status_code=204)


# 图表落盘后由同源路由读回；读写共用同一套路径白名单与根目录。
# SVG 作为顶层文档可执行脚本：显式禁脚本，前端只用 <img> 加载。
@app.get("/artifacts/{rel_path:path}", include_in_schema=False)
def artifact(rel_path: str) -> FileResponse:
    try:
        target = resolve_whitelisted_path(rel_path, _executor.output_dir)
    except GuardrailViolation as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="图表文件不存在")
    return FileResponse(
        target,
        media_type="image/svg+xml" if target.suffix == ".svg" else "application/json",
        headers={"Content-Security-Policy": "default-src 'none'; sandbox",
                 "Cache-Control": "no-store"},
    )


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
