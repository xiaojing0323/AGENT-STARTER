"""工具定义与执行器。

三条硬规则：
1. 模型只负责产出 tool_call，执行、权限、副作用控制全部在应用层。
2. 只读工具走白名单；写操作必须人工审批。
3. 所有调用带幂等键，重复执行返回首次结果。

关卡 6：save_chart 走路径白名单；run_python 默认关闭，启用后只在独立子进程执行。
SQLite 内存库与沙箱都是教学级实现，不是生产容器隔离。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import settings
from .guardrails import GuardrailViolation, validate_sql_readonly, validate_tool_args
from .sandbox import (
    SandboxViolation,
    chart_target_suffix,
    output_base,
    render_chart,
    resolve_whitelisted_path,
    run_python_sandboxed,
    validate_chart_spec,
)
from .tool_args import build_tool_schemas

TOOL_SCHEMAS: list[dict[str, Any]] = build_tool_schemas()

WRITE_TOOLS = {"save_chart", "run_python"}

_DEMO_ROWS = [
    ("2026-01", "华东", "A产品", 120000),
    ("2026-01", "华南", "B产品", 95000),
    ("2026-01", "华北", "A产品", 80000),
    ("2026-02", "华东", "B产品", 200000),
    ("2026-02", "华南", "A产品", 120000),
    ("2026-02", "华北", "B产品", 100000),
]


class ToolExecutor:
    def __init__(self, output_dir: str | Path | None = None) -> None:
        self.output_dir = output_dir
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
        # 动态取 schema：ENABLE_RUN_PYTHON 开关在进程启动后变化也能立即生效。
        validate_tool_args(name, args, build_tool_schemas())

        # SVG spec 的语义校验必须早于审批：否则非法参数会先拿到一次人工批准，
        # 执行失败后模型自纠再发起新写操作，用户就要连点两次「通过」。
        if name == "save_chart" and chart_target_suffix(args.get("path")) == ".svg":
            try:
                validate_chart_spec(args.get("spec"), ".svg")
            except SandboxViolation as exc:
                trace.span("sandbox_violation", tool=name, reason=str(exc))
                raise

        if name in WRITE_TOOLS and settings.require_approval_for_writes and not approved:
            trace.span("approval_required", tool=name, args=args)
            return {"status": "NEEDS_APPROVAL", "tool": name, "args": args}

        key = idempotency_key or f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if key in self._seen:
            result = {**self._seen[key], "cached": True}
        else:
            try:
                result = self._dispatch(name, args)
            except SandboxViolation as exc:
                trace.span("sandbox_violation", tool=name, reason=str(exc))
                raise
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
                target = resolve_whitelisted_path(args["path"], self.output_dir)
                content = render_chart(args["spec"], target.suffix)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                base = output_base(self.output_dir)
                return {"status": "OK", "written": target.relative_to(base).as_posix(),
                        "bytes": len(content.encode("utf-8")), "sandbox": "path_whitelist"}

            if name == "run_python":
                if not settings.enable_run_python:
                    raise SandboxViolation("run_python 未启用（设置 ENABLE_RUN_PYTHON=true）")
                return run_python_sandboxed(
                    args["code"], timeout_s=args.get("timeout_s"), output_dir=self.output_dir
                )

            return {"status": "ERROR", "error": f"unknown tool: {name}"}
        except GuardrailViolation:
            raise
        except Exception as exc:
            return {"status": "ERROR", "error": str(exc)}
