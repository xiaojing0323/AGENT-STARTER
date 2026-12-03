"""关卡 12：把 mcp_server.py 当第三方 MCP 客户端真正连一次。

用 MCP 官方 Python SDK 的 stdio client 起子进程，覆盖：工具/资源发现、
只读调用、写操作待审批、入口独立校验、审计日志落盘。不依赖 Inspector 的 GUI。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextResourceContents

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp_server.py"


def _payload(result: Any) -> dict[str, Any]:
    assert not result.isError, result
    assert result.content and getattr(result.content[0], "text", None)
    return json.loads(result.content[0].text)


def _resource_text(result: Any) -> str:
    """read_resource 返回 Text/Blob 联合类型，先断言再访问 .text。"""
    content = result.contents[0]
    assert isinstance(content, TextResourceContents), type(content)
    return content.text


async def _with_server(tmp_path: Path,
                       fn: Callable[[ClientSession], Awaitable[None]]) -> None:
    audit = tmp_path / "mcp_audit.jsonl"
    trace = tmp_path / "mcp_traces.jsonl"
    env = {
        **os.environ,
        "MCP_AUDIT_LOG": str(audit),
        "MCP_TRACE_PATH": str(trace),
        "MCP_CLIENT_ID": "test-client",
        "PYTHONIOENCODING": "utf-8",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER)],
        env=env,
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await fn(session)
    assert audit.exists(), "MCP 入口审计日志必须落盘"
    assert trace.exists(), "MCP 执行链 trace 必须落盘"


def _run(tmp_path: Path, fn: Callable[[ClientSession], Awaitable[None]]) -> None:
    asyncio.run(_with_server(tmp_path, fn))


def test_third_party_client_discovers_three_tools_and_resources(tmp_path: Path) -> None:
    async def check(session: ClientSession) -> None:
        tools = await session.list_tools()
        names = [tool.name for tool in tools.tools]
        assert len(names) == 3, names
        assert set(names) == {"query_sql", "describe_table", "save_chart"}
        assert "审批" in next(t.description or "" for t in tools.tools if t.name == "save_chart")

        resources = await session.list_resources()
        uris = [str(resource.uri) for resource in resources.resources]
        assert "agent://tools" in uris and "agent://audit" in uris
        catalog = await session.read_resource("agent://tools")
        data = json.loads(_resource_text(catalog))
        assert [item["name"] for item in data["tools"]] == names
        assert next(item for item in data["tools"]
                    if item["name"] == "save_chart")["requires_approval"] is True

        assert _payload(await session.call_tool("describe_table", {}))["status"] == "OK"

    _run(tmp_path, check)


def test_readonly_calls_and_independent_validation_are_audited(tmp_path: Path) -> None:
    async def check(session: ClientSession) -> None:
        described = _payload(await session.call_tool("describe_table", {}))
        assert described["status"] == "OK" and described["row_count"] == 6

        queried = _payload(await session.call_tool(
            "query_sql", {"sql": "SELECT region, SUM(amount) AS total FROM sales GROUP BY region"}
        ))
        assert queried["status"] == "OK" and len(queried["rows"]) == 3

        blocked = _payload(await session.call_tool("query_sql", {"sql": "DELETE FROM sales"}))
        assert blocked["status"] == "ERROR" and "护栏拦截" in blocked["error"]

        # 这两条能过 FastMCP 的注解校验（都是 str），必须被 MCP 入口自己的规则拦下
        too_long = _payload(await session.call_tool(
            "query_sql", {"sql": "SELECT " + "x" * 2500}
        ))
        assert too_long["status"] == "ERROR" and "MCP 参数校验失败" in too_long["error"]

        traversal = _payload(await session.call_tool(
            "save_chart", {"path": "../etc/passwd", "spec": {"labels": ["a"], "values": [1]}}
        ))
        assert traversal["status"] == "ERROR" and "相对路径" in traversal["error"]

    _run(tmp_path, check)
    records = [json.loads(line) for line in
               (tmp_path / "mcp_audit.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [record["status"] for record in records] == [
        "OK", "OK", "BLOCKED", "VALIDATION_ERROR", "VALIDATION_ERROR"
    ]
    assert all(record["client_id"] == "test-client" for record in records)
    assert all(record["tool"] and record["latency_ms"] >= 0 for record in records)
    assert records[3]["detail"].startswith("sql 超过")
    assert records[4]["tool"] == "save_chart"
    # 校验失败没有进执行层，因此 trace 里不能有这两次 tool span
    spans = [json.loads(line) for line in
             (tmp_path / "mcp_traces.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len([span for span in spans if span["span"] == "tool"]) == 2


def test_write_tool_returns_needs_approval_without_side_effect(tmp_path: Path) -> None:
    name = f"mcp-{uuid.uuid4().hex[:8]}.svg"

    async def check(session: ClientSession) -> None:
        result = await session.call_tool(
            "save_chart", {"path": f"charts/{name}", "spec": {"labels": ["a"], "values": [1]}}
        )
        payload = _payload(result)
        assert payload["status"] == "NEEDS_APPROVAL"
        assert payload["tool"] == "save_chart"
        assert "written" not in payload
        assert not (ROOT / "artifacts" / "charts" / name).exists()

        audit = await session.read_resource("agent://audit")
        records = json.loads(_resource_text(audit))["records"]
        assert records[-1]["status"] == "NEEDS_APPROVAL"

    _run(tmp_path, check)
