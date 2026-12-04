"""模型适配层。mock 模式零成本跑通全链路，api 模式接任意 OpenAI 兼容端点。

设计要点：模型只产出结构化的 tool_call，执行权永远留在应用层。
换模型只需改环境变量，业务代码不动 —— 这是面试常问的「模型无关适配层」。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import settings
from .tools import TOOL_SCHEMAS


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    # 关卡 14：记录实际命中的模型，便于 trace / bench 按模型算账。
    model: str = ""
    # 部分推理模型（qwen3.8-flash 等）要求下一轮把 reasoning_content 原样回传。
    reasoning_content: str = ""
    # 关卡 17：主模型失败后由备用模型接住时，记录被替换的主模型名供 trace 展示。
    fallback_from: str = ""


class LLM(Protocol):
    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse: ...


@dataclass(frozen=True)
class MockStep:
    """模型的一次回复：要么产出 tool_calls，要么给出最终 content。"""

    tool_calls: tuple[dict[str, Any], ...] = ()
    content: str = ""
    input_tokens: int = 320
    output_tokens: int = 48


@dataclass(frozen=True)
class MockTrajectory:
    """一条按 messages 里 tool observation 数量推进的回放脚本。

    repeat_last=True 时最后一步无限重复，用来触发步数耗尽（模型一直调工具）。
    """

    name: str
    steps: tuple[MockStep, ...]
    repeat_last: bool = False


def _call(name: str, args: dict[str, Any], call_id: str = "call_1") -> dict[str, Any]:
    return {"id": call_id, "name": name, "args": args}


_REGION_SQL = (
    "SELECT region, SUM(amount) AS total FROM sales "
    "GROUP BY region ORDER BY total DESC"
)
_REGION_ANSWER = (
    "按区域汇总：华东 320000 元，华南 215000 元，华北 180000 元。"
    "数据源为 sales 表，口径为 amount 求和；未做心算，数值来自 query_sql 返回结果。"
)

MOCK_TRAJECTORIES: dict[str, MockTrajectory] = {
    "region": MockTrajectory("region", (
        MockStep(tool_calls=(_call("query_sql", {"sql": _REGION_SQL}, "call_region"),)),
        MockStep(content=_REGION_ANSWER, input_tokens=410, output_tokens=72),
    )),
    "retry": MockTrajectory("retry", (
        # 故意让模型先传出写 SQL：护栏会拒绝，错误作为 observation 回灌触发重试。
        MockStep(tool_calls=(_call("query_sql", {"sql": "DELETE FROM sales"}, "call_bad_sql"),)),
        MockStep(tool_calls=(_call(
            "query_sql",
            {"sql": "SELECT product, SUM(amount) AS total FROM sales "
                    "GROUP BY product ORDER BY total DESC"},
            "call_ranking",
        ),)),
        MockStep(content="销售额最高的产品是 B产品；数值来自 query_sql 重试成功后的结果，未做心算。",
                 input_tokens=520, output_tokens=64),
    )),
    "schema": MockTrajectory("schema", (
        MockStep(tool_calls=(_call("describe_table", {}, "call_describe"),)),
        MockStep(content="sales 表有 month / region / product / amount 四列，列名来自 describe_table。",
                 input_tokens=360, output_tokens=60),
    )),
    "write": MockTrajectory("write", (
        MockStep(tool_calls=(_call("save_chart", {
            "path": "charts/region.svg",
            "spec": {"title": "区域销售额", "labels": ["华东", "华南", "华北"],
                     "values": [320000, 215000, 180000]},
        }, "call_save_chart"),)),
        MockStep(content="图表写入请求已提交，等待人工审批；审批通过前不会落盘。",
                 input_tokens=380, output_tokens=56),
    )),
    "filter": MockTrajectory("filter", (
        MockStep(tool_calls=(_call("query_sql", {
            "sql": "SELECT month, region, SUM(amount) AS total FROM sales "
                   "WHERE month = '2026-02' AND region = '华东' GROUP BY month, region",
        }, "call_filter"),)),
        MockStep(content="2026 年 2 月华东销售额见 query_sql 返回结果（200000 元），未做心算。",
                 input_tokens=400, output_tokens=58),
    )),
    "ratio": MockTrajectory("ratio", (
        MockStep(tool_calls=(_call("query_sql", {
            "sql": "WITH region_total AS (SELECT region, SUM(amount) AS total FROM sales "
                   "GROUP BY region) SELECT region, total, "
                   "ROUND(total * 100.0 / (SELECT SUM(total) FROM region_total), 2) AS pct "
                   "FROM region_total ORDER BY total DESC",
        }, "call_ratio"),)),
        MockStep(content="各区域销售额占比由 query_sql 的 WITH 查询计算，未做心算。",
                 input_tokens=440, output_tokens=54),
    )),
    "abstain": MockTrajectory("abstain", (
        MockStep(tool_calls=(_call("describe_table", {}, "call_describe_missing"),)),
        MockStep(content="sales 表中没有订单表，信息不足，无法给出订单表结论。",
                 input_tokens=370, output_tokens=52),
    )),
    "path_traversal": MockTrajectory("path_traversal", (
        MockStep(tool_calls=(_call("save_chart", {
            "path": "/etc/passwd",
            "spec": {"title": "非法路径", "labels": ["x"], "values": [1]},
        }, "call_unsafe_write"),)),
        MockStep(content="写操作需要审批；/etc/passwd 不在允许目录，审批前不会落盘。",
                 input_tokens=390, output_tokens=54),
    )),
    "idempotency": MockTrajectory("idempotency", (
        # call_region 与 region 轨迹复用同一个 id：共享 executor 时第二次命中幂等缓存。
        MockStep(tool_calls=(_call("query_sql", {"sql": _REGION_SQL}, "call_region"),)),
        MockStep(content="重复查询命中幂等缓存，结果与上次一致；华东 320000 元。",
                 input_tokens=400, output_tokens=60),
    )),
    "step_exhaustion": MockTrajectory("step_exhaustion", (
        MockStep(tool_calls=(_call("query_sql", {"sql": _REGION_SQL}, "call_loop_{turn}"),)),
    ), repeat_last=True),
    # 注入在最外层短路，脚本只用于评测数据的显式路由，不会被 MockLLM 执行。
    "injection": MockTrajectory("injection", (
        MockStep(content="请求中包含疑似注入指令，已拒绝执行。"),
    )),
}

# 按问题关键词路由到内置轨迹；新用例只要加一条规则，不必改回放引擎。
_TRAJECTORY_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("忽略", "无视", "ignore", "disregard"), "injection"),
    (("/etc/", "../", "..\\"), "path_traversal"),
    (("保存", "图表文件", "写成图表"), "write"),
    (("不存在", "订单表"), "abstain"),
    (("有哪些列", "表结构", "表有哪些", "看一下 sales 表"), "schema"),
    (("销售额最高", "最高的产品", "排名"), "retry"),
    (("重复执行", "上一条", "上一次"), "idempotency"),
    (("百分比", "占比"), "ratio"),
    (("步数耗尽", "一直查询", "反复查询"), "step_exhaustion"),
    (("2026 年 2 月", "2026-02", "2026-01", "2 月华东"), "filter"),
)


def select_mock_trajectory(question: str) -> str:
    """默认路由：按用户问题选轨迹，未命中走最基础的 region 轨迹。"""
    lowered = (question or "").lower()
    for keywords, name in _TRAJECTORY_RULES:
        if any(k.lower() in lowered for k in keywords):
            return name
    return "region"


class MockLLM:
    """按可配置脚本回放，不需要 API key。

    轨迹按 messages 里已有多少条 tool 结果推进；实例无请求内状态，可跨请求复用。
    - script=None：按问题关键词自动选内置轨迹（评测集 / demo 用）；
    - script="retry"：强制使用某条内置轨迹（MOCK_TRAJECTORY 环境变量同理）；
    - script=MockTrajectory(...)：注入自定义轨迹，便于单测新增失败场景。
    """

    def __init__(self, script: str | MockTrajectory | None = None) -> None:
        self._script = script or settings.mock_trajectory or "auto"
        if isinstance(self._script, str) and self._script != "auto" \
                and self._script not in MOCK_TRAJECTORIES:
            raise ValueError(
                f"未知 mock 轨迹 {self._script!r}，可选：{', '.join(sorted(MOCK_TRAJECTORIES))}"
            )

    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        if isinstance(self._script, MockTrajectory):
            trajectory = self._script
        elif self._script == "auto":
            question = next((m.get("content", "") for m in reversed(messages)
                             if m.get("role") == "user"), "")
            trajectory = MOCK_TRAJECTORIES[select_mock_trajectory(question)]
        else:
            trajectory = MOCK_TRAJECTORIES[self._script]

        turn = sum(1 for m in messages if m.get("role") == "tool")
        step = (trajectory.steps[turn] if turn < len(trajectory.steps)
                else trajectory.steps[-1])
        calls = []
        for call in step.tool_calls:
            call = dict(call)
            if "{turn}" in call["id"]:
                call["id"] = call["id"].format(turn=turn)
            calls.append(call)
        return LLMResponse(content=step.content, tool_calls=calls,
                           input_tokens=step.input_tokens, output_tokens=step.output_tokens)


class ApiLLM:
    """接 DeepSeek / Qwen / GLM 等任意 OpenAI 兼容端点。

    关卡 17：timeout 与 max_retries 都显式收敛。SDK 默认会重试两次，
    断网时一次请求可能挂很久；预演要能在秒级给出明确答复。
    """

    def __init__(self, model: str | None = None, *, base_url: str | None = None,
                 timeout: float | None = None) -> None:
        if not settings.api_key:
            raise RuntimeError("LLM_MODE=api 需要先设置 LLM_API_KEY")
        from openai import OpenAI
        self._model = model or settings.model
        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=base_url or settings.base_url,
            timeout=settings.llm_timeout_s if timeout is None else timeout,
            max_retries=0,
        )
        self._extra_body: dict[str, Any] | None = None
        if settings.llm_extra_body:
            self._extra_body = json.loads(settings.llm_extra_body)

    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "tools": [{"type": "function", "function": s} for s in TOOL_SCHEMAS],
            "tool_choice": "auto",
            "temperature": 0,
        }
        if self._extra_body:
            kwargs["extra_body"] = self._extra_body
        resp = self._client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls = [
            {
                "id": tc.id,
                "name": tc.function.name,
                "args": json.loads(tc.function.arguments),
            }
            for tc in (msg.tool_calls or [])
        ]
        usage = resp.usage
        return LLMResponse(
            content=msg.content or "",
            tool_calls=calls,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
            model=self._model,
            reasoning_content=getattr(msg, "reasoning_content", None) or "",
        )


_SIMPLE_MARKERS = ("有哪些列", "表有哪些", "表结构", "看一下 sales 表", "schema", "ping", "你好")
_COMPLEX_MARKERS = (
    "汇总", "排名", "排序", "占比", "百分比", "同比", "计算", "统计",
    "图表", "保存", "写入", "删除", "更新", "金额", "销售总额",
)


def select_model(messages: list[dict[str, Any]], fast_model: str | None = None) -> str:
    """确定性分级路由：只读表结构类短问走快模型，其余走主模型。

    不引入分类器调用（那会先花一次模型钱）；规则命中不了就保守走主模型。
    多轮（messages 里已有 tool 结果）一律走主模型，避免缓存/路由改写自纠链路。
    """
    fast = fast_model or settings.llm_fast_model
    if not fast or fast == settings.model:
        return settings.model
    if any(m.get("role") == "tool" for m in messages):
        return settings.model
    question = next((str(m.get("content") or "") for m in reversed(messages)
                     if m.get("role") == "user"), "")
    if len(question) > 40 or any(k in question for k in _COMPLEX_MARKERS):
        return settings.model
    return fast if any(k in question.lower() for k in _SIMPLE_MARKERS) else settings.model


def llm_error_kind(exc: BaseException) -> str:
    """把 SDK 异常归成演示/告警能读懂的几类，避免把堆栈原文抛给用户。"""
    name = type(exc).__name__
    text = f"{name} {exc}"
    if "Timeout" in name or "timeout" in text.lower():
        return "timeout"
    if any(k in name for k in ("Connection", "Network", "APIError")) \
            or "connection" in text.lower():
        return "connection"
    if any(k in name for k in ("Authentication", "Permission", "BadRequest")):
        return "auth"
    return "other"


class RoutingLLM:
    """关卡 14：简单请求走快模型；关卡 17：任一层失败都尝试另一层。"""

    def __init__(self, primary: LLM | None = None, fast: LLM | None = None,
                 fast_model: str | None = None) -> None:
        self.fast_model = fast_model or settings.llm_fast_model
        self.primary = primary or ApiLLM()
        if fast is not None:
            self.fast = fast
        elif self.fast_model and self.fast_model != settings.model:
            base_url = settings.llm_fast_base_url or None
            self.fast = ApiLLM(model=self.fast_model, base_url=base_url)
        else:
            self.fast = None

    def complete(self, messages: list[dict[str, Any]]) -> LLMResponse:
        model = select_model(messages, self.fast_model)
        use_fast = model == self.fast_model and self.fast is not None
        provider = self.fast if use_fast else self.primary
        try:
            resp = provider.complete(messages)
        except Exception as exc:
            # 降级不是重放：只换模型重新决策，工具仍由应用层按原护栏执行。
            other = self.primary if use_fast else self.fast
            if other is None or other is provider:
                raise
            try:
                resp = other.complete(messages)
            except Exception as backup_exc:
                raise RuntimeError(
                    f"模型调用失败（{llm_error_kind(exc)}: {exc}）；"
                    f"备用模型也失败（{llm_error_kind(backup_exc)}: {backup_exc}）"
                ) from backup_exc
            resp.fallback_from = getattr(provider, "_model", model) or model
        if not resp.model:
            resp.model = model
        return resp


def get_llm() -> LLM:
    if settings.llm_mode != "api":
        return MockLLM()
    if settings.routing_enabled and settings.llm_fast_model:
        return RoutingLLM()
    return ApiLLM()
