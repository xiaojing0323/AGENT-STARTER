"""工具定义与执行器。

三条硬规则：
1. 模型只负责产出 tool_call，执行、权限、副作用控制全部在应用层。
2. 只读工具走白名单；写操作必须人工审批。
3. 所有调用带幂等键，重复执行返回首次结果。

注意：这里的 SQLite 内存库和 save_chart stub 是教学用途，不是真沙箱。
TODO(关卡 6): 把 run_python 类工具放进独立进程 + 资源限制 + 路径白名单。
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from .config import settings
from .guardrails import GuardrailViolation, validate_sql_readonly, validate_tool_args

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "query_sql",
        "description": "对 sales 表执行只读 SQL 查询，返回 JSON 行。仅允许 SELECT。",
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "只读 SELECT 语句"}
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "describe_table",
        "description": "查看 sales 表的列名与行数，用于生成 SQL 前确认 schema。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "save_chart",
        "description": "把图表配置写入本地文件。写操作，需要人工审批。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "spec": {"type": "object"},
            },
            "required": ["path", "spec"],
            "additionalProperties": False,
        },
    },
]

WRITE_TOOLS = {"save_chart"}

_DEMO_ROWS = [
    ("2026-01", "华东", "A产品", 120000),
    ("2026-01", "华南", "B产品", 95000),
    ("2026-01", "华北", "A产品", 80000),
    ("2026-02", "华东", "B产品", 200000),
    ("2026-02", "华南", "A产品", 120000),
    ("2026-02", "华北", "B产品", 100000),
]


class ToolExecutor:
    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.execute(
            "CREATE TABLE sales (month TEXT, region TEXT, product TEXT, amount INTEGER)"
        )
        self._conn.executemany("INSERT INTO sales VALUES (?, ?, ?, ?)", _DEMO_ROWS)
        self._conn.commit()
        self._seen: dict[str, dict[str, Any]] = {}

    def execute(
        self,
        name: str,
        args: dict[str, Any],
        *,
        trace,
        approved: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        validate_tool_args(name, args, TOOL_SCHEMAS)

        if name in WRITE_TOOLS and settings.require_approval_for_writes and not approved:
            trace.span("approval_required", tool=name, args=args)
            return {"status": "NEEDS_APPROVAL", "tool": name, "args": args}

        key = idempotency_key or f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if key in self._seen:
            result = {**self._seen[key], "cached": True}
        else:
            result = self._dispatch(name, args)
            self._seen[key] = result

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        trace.span(
            "tool",
            tool=name,
            args=args,
            ok=result.get("status") == "OK",
            latency_ms=latency_ms,
            cached=result.get("cached", False),
        )
        return result

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "query_sql":
                validate_sql_readonly(args["sql"])
                sql = args["sql"].strip().rstrip(";")
                if "limit" not in sql.lower():
                    sql += " LIMIT 200"
                cur = self._conn.execute(sql)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                return {"status": "OK", "columns": cols, "rows": rows}

            if name == "describe_table":
                cur = self._conn.execute("PRAGMA table_info(sales)")
                cols = [{"name": r[1], "type": r[2]} for r in cur.fetchall()]
                count = self._conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
                return {"status": "OK", "columns": cols, "row_count": count}

            if name == "save_chart":
                # TODO(关卡 6): 校验路径白名单，真正渲染图表并落盘。
                return {"status": "OK", "written": args["path"], "note": "stub"}

            return {"status": "ERROR", "error": f"unknown tool: {name}"}
        except GuardrailViolation:
            raise
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc)}
