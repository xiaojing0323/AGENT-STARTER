"""工具入参的 Pydantic 模型定义。

一份定义两处复用：model_json_schema() 生成给 LLM 的 tool schema，
model_validate() 在工具执行前做严格校验。校验只发生在应用层，
模型仍然只输出 JSON。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .config import settings


class _StrictArgs(BaseModel):
    """拒绝隐式类型转换与多余字段，严格拦下模型传错参数。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class QuerySqlArgs(_StrictArgs):
    sql: str = Field(description="只读 SELECT 语句")


class DescribeTableArgs(_StrictArgs):
    pass


class SvgChartSpec(_StrictArgs):
    """SVG 渲染器实际接受的 spec：只认顶层 labels / values。"""
    title: str | None = None
    labels: list[str]
    values: list[int | float]


class SaveChartArgs(_StrictArgs):
    path: str = Field(description="输出路径，仅允许白名单目录下的 .json / .svg 相对路径")
    spec: dict[str, Any] | SvgChartSpec = Field(
        description=(
            "图表配置。写 .svg 时必须使用 SvgChartSpec：顶层 labels（字符串数组）"
            "和 values（数字数组）等长且非空；不要使用 data.labels / datasets / "
            "options 等 Chart.js 嵌套结构。"
        )
    )


class RunPythonArgs(_StrictArgs):
    code: str = Field(max_length=4000, description="在隔离子进程中运行的短脚本")
    timeout_s: int | None = Field(default=None, ge=1, le=10)


TOOL_ARGS_MODELS: dict[str, type[BaseModel]] = {
    "query_sql": QuerySqlArgs,
    "describe_table": DescribeTableArgs,
    "save_chart": SaveChartArgs,
    "run_python": RunPythonArgs,
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "query_sql": "对 sales 表执行只读 SQL 查询，返回 JSON 行。仅允许 SELECT。",
    "describe_table": "查看 sales 表的列名与行数，用于生成 SQL 前确认 schema。",
    "save_chart": (
        "把图表配置写入 artifacts/charts 下的 .json / .svg 文件。写操作，需要人工审批。"
        "注意：.svg 的 spec 必须是顶层 labels / values 等长数组，不要传 Chart.js 风格的 "
        "data.labels / datasets / options。"
    ),
    "run_python": "在隔离子进程运行短脚本，默认关闭；启用后仍需人工审批。",
}


def build_tool_schemas(include_privileged: bool | None = None) -> list[dict[str, Any]]:
    """由 Pydantic 模型生成 OpenAI function calling 所需的 schema。

    特权工具 run_python 默认不暴露给模型；只有显式开启开关才会出现在 schema 里。
    """
    if include_privileged is None:
        include_privileged = settings.enable_run_python
    return [
        {
            "name": name,
            "description": TOOL_DESCRIPTIONS[name],
            "parameters": model.model_json_schema(),
        }
        for name, model in TOOL_ARGS_MODELS.items()
        if include_privileged or name != "run_python"
    ]
