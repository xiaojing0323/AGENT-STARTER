"""FastAPI 入口。启动：uvicorn agent.main:app --reload --port 8000

关卡 7：`/approve` 不再是占位实现。它从 CheckpointStore 认领断点，
只重放被审批的那一次工具调用，再用同一个 run_id 续跑到最终答案。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .auth import AccessGuard
from .cache import get_answer_cache
from .checkpoint import (
    COMPLETED,
    WAITING,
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
from .memory import ContextBudget, MemoryContext, MemoryStore
from .sandbox import resolve_whitelisted_path
from .tools import ToolExecutor
from .trace import Trace

WEB_DIR = Path(__file__).resolve().parents[1] / "web"

app = FastAPI(title="Data Agent Starter", version="0.1.0")
_executor = ToolExecutor()
_store = CheckpointStore()
_memory = MemoryStore()  # 关卡 9：sessions/ 与 profiles/ 落盘
_traces: dict[str, Trace] = {}  # run_id -> Trace，供 /feedback 把 score 挂回同一次 trace

# 关卡 20：公网鉴权。DEMO_TOKEN 为空时 guard.enabled=False，中间件整段放行。
_guard = AccessGuard(
    token=settings.demo_token,
    rate_limit_per_minute=settings.rate_limit_per_minute,
    daily_request_limit=settings.daily_request_limit,
    daily_budget_usd=settings.daily_budget_usd,
)
# 首页与静态资源必须匿名可达，否则访客连输入口令的页面都打不开。
_PUBLIC_PATHS = frozenset({"/", "/health", "/favicon.ico", "/apple-touch-icon.png"})
_REJECT_TEXT = {
    "rate_limited": "请求过于频繁，请稍后再试",
    "request_cap": "今日请求数已达上限，请明天再来",
    "budget_cap": "今日演示预算已用尽，请明天再来",
}


@app.middleware("http")
async def access_control(request: Request, call_next):
    path = request.url.path
    if not _guard.enabled or path in _PUBLIC_PATHS or path.startswith("/static/"):
        return await call_next(request)
    if not _guard.check_token(request.headers.get("x-demo-token", "")):
        return JSONResponse(
            status_code=401,
            content={"detail": "缺少或错误的访问口令，请在页面右上角输入后重试"},
            headers={"WWW-Authenticate": "DemoToken"},
        )
    client = request.client.host if request.client else "unknown"
    allowed, reason = _guard.admit(client)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": _REJECT_TEXT.get(reason, "访问被拒绝"), "reason": reason},
            headers={"Retry-After": "60" if reason == "rate_limited" else "86400"},
        )
    return await call_next(request)


class AskRequest(BaseModel):
    question: str
    impl: str | None = None
    # 关卡 9：不传这两个字段时保持关卡 8 之前的无状态契约（响应形状不变）。
    session_id: str | None = None
    user_id: str | None = None


class PreferencesRequest(BaseModel):
    user_id: str
    preferences: dict[str, object]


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
            "approval_lease_seconds": _store.lease_seconds,
            "memory_dir": str(_memory.dir),
            "semantic_cache": get_answer_cache().describe(),
            "routing": {"enabled": settings.routing_enabled,
                        "fast_model": settings.llm_fast_model,
                        "primary_model": settings.model},
            "context_budget": ContextBudget.from_settings().describe(),
            "access_control": _guard.status()}


@app.post("/ask")
def ask(req: AskRequest) -> dict:
    impl = req.impl or settings.agent_impl
    trace = Trace()
    try:
        memory = (MemoryContext(store=_memory, session_id=req.session_id,
                                user_id=req.user_id, question=req.question)
                  if req.session_id or req.user_id else None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result = _run(req.question, impl, trace, memory)
    _traces[result["run_id"]] = trace
    if len(_traces) > 1000:  # 教学进程内注册表，留最近 1000 条即可
        _traces.pop(next(iter(_traces)))
    if memory is not None and memory.last_report is not None:
        result["context"] = memory.last_report
    # 只有正常完成的问答才写入会话状态；注入被拦与等待审批的轮次不污染长期记忆。
    if memory is not None and req.session_id and result.get("answer") \
            and not result.get("blocked") and result.get("status") != WAITING:
        _memory.record_turn(req.session_id, req.question, result["answer"],
                            report=memory.last_report)
    # 关卡 20：按本轮真实 llm span 的 cost_usd 记账，价格未配置时记 0。
    _guard.record_cost(_run_cost_usd(trace))
    return result


@app.post("/approve")
def approve(req: ApproveRequest) -> dict:
    try:
        cp = _store.load(req.run_id) or {}
        ids = cp.get("memory")
        result = resume_run(
            req.run_id, approved=req.approved, store=_store, executor=_executor,
            llm_factory=get_llm, force=req.force,
            memory_factory=lambda raw: MemoryContext.from_checkpoint(_memory, raw),
        )
    except CheckpointNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CheckpointConflict, CheckpointError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 恢复后沿用同一个 run_id 的 Trace，让 /feedback 挂回同一次请求。
    trace = result.pop("_trace", None)
    if trace is not None:
        _traces[req.run_id] = trace
    if ids and ids.get("session_id") and result.get("status") == COMPLETED \
            and result.get("answer"):
        _memory.record_turn(ids["session_id"], cp.get("question", ""), result["answer"])
    # 审批续跑同样调用模型，按同一个 run_id 的 llm span 记账。
    resumed_trace = _traces.get(req.run_id)
    if resumed_trace is not None:
        _guard.record_cost(_run_cost_usd(resumed_trace))
    return result


@app.post("/preferences")
def set_preferences(req: PreferencesRequest) -> dict:
    """关卡 9：长期偏好只能由显式 API 写入，不从模型输出 / 工具返回里自动抽取。"""
    try:
        profile = _memory.set_preferences(req.user_id, req.preferences)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user_id": profile["user_id"], "preferences": profile["preferences"],
            "updated_at": profile["updated_at"]}


@app.get("/memory")
def memory_snapshot(session_id: str | None = None,
                    user_id: str | None = None) -> dict:
    """关卡 9：三层记忆只读快照 + 最近一次上下文预算报告，用于现场验收。"""
    try:
        return _memory.snapshot(session_id, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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


def _run_cost_usd(trace: Trace) -> float:
    """从本轮 trace 的 llm span 累加真实成本；无定价时 span 里 cost_usd 为 0。"""
    total = 0.0
    for record in _read_trace_records(Path(settings.trace_path)):
        if record.get("run_id") == trace.run_id and record.get("span") == "llm":
            total += float(record.get("cost_usd", 0) or 0)
    return total


def _read_trace_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def _run(question: str, impl: str, trace: Trace,
         memory: MemoryContext | None = None) -> dict:
    if detect_prompt_injection(question):
        trace.span("guardrail", event="prompt_injection_blocked", blocked=True)
        return {"answer": "请求中包含疑似注入指令，已拒绝执行。",
                "blocked": True, "tool_events": [], "tokens": 0, **trace.summary()}
    llm = get_llm()
    if impl == "graph":
        from .graph import run_agent_graph
        return run_agent_graph(question, llm, _executor, trace, store=_store,
                               memory=memory)
    return run_agent(question, llm, _executor, trace, store=_store, memory=memory)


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
