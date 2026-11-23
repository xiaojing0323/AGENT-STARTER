"""把工具集以 MCP Server 暴露，对应 PLAN.md 关卡 12。

调试：npx @modelcontextprotocol/inspector python mcp_server.py
验证：能被第三方客户端发现 3 个工具，且写操作仍需审批。

注意：这里复用 ToolExecutor，但 MCP 侧还缺独立的输入校验与审计日志，
关卡 12 要求补齐后再对外暴露。
"""
from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from agent.tools import ToolExecutor
from agent.trace import Trace

mcp = FastMCP("data-agent")
_executor = ToolExecutor()
_trace = Trace(path="mcp_traces.jsonl")


@mcp.tool()
def query_sql(sql: str) -> str:
    """对 sales 表执行只读 SQL 查询，仅允许 SELECT。"""
    result = _executor.execute("query_sql", {"sql": sql}, trace=_trace)
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def describe_table() -> str:
    """查看 sales 表的列名、类型与行数。"""
    result = _executor.execute("describe_table", {}, trace=_trace)
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def save_chart(path: str, spec: dict) -> str:
    """保存图表配置。写操作，返回待审批状态。"""
    result = _executor.execute("save_chart", {"path": path, "spec": spec}, trace=_trace)
    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run()
