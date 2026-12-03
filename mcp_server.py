"""把工具集以 MCP Server 暴露，对应 PLAN.md 关卡 12。

调试：npx @modelcontextprotocol/inspector python mcp_server.py
验收：第三方客户端能发现 3 个工具 + 2 个只读 resource；写操作仍返回 NEEDS_APPROVAL。

MCP 是进程外边界：入口做独立输入校验 + 审计日志，执行仍复用 ToolExecutor 的护栏。
工具函数刻意不接收 approved 参数——外部客户端不能绕过应用层的人工审批。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP  # pyright: ignore[reportAttributeAccessIssue]
from pydantic import ValidationError

from agent.config import settings
from agent.guardrails import GuardrailViolation
from agent.sandbox import SandboxViolation
from agent.tool_args import TOOL_ARGS_MODELS, build_tool_schemas
from agent.tools import WRITE_TOOLS, ToolExecutor
from agent.trace import Trace

mcp = FastMCP("data-agent")
_executor = ToolExecutor()
_trace = Trace(path=settings.mcp_trace_path)

MAX_SQL_CHARS = 2000
MAX_PATH_CHARS = 260
MAX_SPEC_CHARS = 64_000
AUDIT_TAIL = 20


class McpValidationError(ValueError):
    """MCP 入口校验失败：不把 Pydantic 堆栈抛给第三方客户端。"""


def validate_mcp_args(name: str, args: Any) -> dict[str, Any]:
    """MCP 边界校验：同一份 Pydantic 定义 + 进程外入口特有的长度/路径限制。

    规则只有一份（TOOL_ARGS_MODELS），避免与执行层两套 schema 漂移；
    长度/相对路径是 MCP 入口额外的一层，先拦先审计，别等执行层再拒。
    """
    model = TOOL_ARGS_MODELS.get(name)
    if model is None:
        raise McpValidationError(f"MCP 未暴露工具：{name}")
    if not isinstance(args, dict):
        raise McpValidationError("args 必须是 object")
    try:
        parsed = model.model_validate(args)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        )
        raise McpValidationError(details) from exc

    data = parsed.model_dump()
    sql = data.get("sql")
    if isinstance(sql, str) and len(sql) > MAX_SQL_CHARS:
        raise McpValidationError(f"sql 超过 {MAX_SQL_CHARS} 字符")

    path = data.get("path")
    if isinstance(path, str):
        if len(path) > MAX_PATH_CHARS:
            raise McpValidationError(f"path 超过 {MAX_PATH_CHARS} 字符")
        if Path(path).drive or Path(path).is_absolute() or ".." in Path(path).parts:
            raise McpValidationError("path 必须是白名单目录下的相对路径")

    spec = data.get("spec")
    if spec is not None and len(json.dumps(spec, ensure_ascii=False, default=str)) > MAX_SPEC_CHARS:
        raise McpValidationError(f"spec 超过 {MAX_SPEC_CHARS} 字符")
    return data


def _redact(args: dict[str, Any]) -> dict[str, Any]:
    """审计里留参数摘要，但截断大字段，避免日志被 SQL/图表配置撑爆。"""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > 200:
            out[key] = value[:200] + "…(truncated)"
        else:
            out[key] = value
    return out


def _audit(event: str, *, name: str, args: dict[str, Any], status: str,
           detail: str = "", latency_ms: float = 0.0) -> None:
    """每次入口调用都记一条，校验失败/护栏拦截也要记——trace 此时可能没有 span。"""
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "client_id": settings.mcp_client_id,
        "event": event,
        "tool": name,
        "args": _redact(args),
        "status": status,
        "detail": detail,
        "latency_ms": round(latency_ms, 2),
        "trace_run_id": _trace.run_id,
    }
    with open(settings.mcp_audit_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _call(name: str, args: Any) -> str:
    started = time.perf_counter()
    raw = args if isinstance(args, dict) else {}
    try:
        checked = validate_mcp_args(name, args)
    except McpValidationError as exc:
        _audit("validation_error", name=name, args=raw, status="VALIDATION_ERROR",
               detail=str(exc), latency_ms=(time.perf_counter() - started) * 1000)
        return _json({"status": "ERROR", "tool": name,
                      "error": f"MCP 参数校验失败：{exc}"})

    try:
        result = _executor.execute(name, checked, trace=_trace)
    except (GuardrailViolation, SandboxViolation) as exc:
        _audit("blocked", name=name, args=raw, status="BLOCKED", detail=str(exc),
               latency_ms=(time.perf_counter() - started) * 1000)
        return _json({"status": "ERROR", "tool": name, "error": f"护栏拦截：{exc}"})
    except Exception as exc:
        _audit("tool_error", name=name, args=raw, status="ERROR", detail=str(exc),
               latency_ms=(time.perf_counter() - started) * 1000)
        return _json({"status": "ERROR", "tool": name, "error": str(exc)})

    _audit("call", name=name, args=raw, status=result.get("status", "OK"),
           latency_ms=(time.perf_counter() - started) * 1000)
    return _json(result)


@mcp.tool()
def query_sql(sql: str) -> str:
    """对 sales 表执行只读 SQL 查询，仅允许 SELECT。"""
    return _call("query_sql", {"sql": sql})


@mcp.tool()
def describe_table() -> str:
    """查看 sales 表的列名、类型与行数。"""
    return _call("describe_table", {})


@mcp.tool()
def save_chart(path: str, spec: dict[str, Any]) -> str:
    """保存图表配置。写操作，返回待审批状态；审批只能在应用层 /approve 完成。"""
    return _call("save_chart", {"path": path, "spec": spec})


@mcp.resource("agent://tools")
def tool_catalog() -> str:
    """只读工具目录：resources 提供被动上下文，tools 才是可执行动作。"""
    tools = [
        {
            "name": schema["name"],
            "description": schema["description"],
            "inputSchema": schema["parameters"],
            "requires_approval": schema["name"] in WRITE_TOOLS,
        }
        for schema in build_tool_schemas()
        if schema["name"] != "run_python"
    ]
    return _json({"tools": tools,
                  "note": "run_python 默认不暴露；写操作返回 NEEDS_APPROVAL，需应用层 /approve 才落盘。"})


@mcp.resource("agent://audit")
def audit_recent() -> str:
    """最近 20 条 MCP 审计记录（只读快照，含被拒调用）。"""
    try:
        with open(settings.mcp_audit_log, encoding="utf-8") as f:
            lines = f.readlines()[-AUDIT_TAIL:]
        records = [json.loads(line) for line in lines]
    except FileNotFoundError:
        records = []
    return _json({"count": len(records), "records": records})


if __name__ == "__main__":
    mcp.run()
