"""应用层护栏。这些检查必须写在模型之外，不能只靠 system prompt 声明。

面试要点：注入防护是分层防御，这里的规则匹配只是第一层；
生产还需要轻量分类器、输出校验、最小权限凭据与不可逆动作人工确认。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class GuardrailViolation(Exception):
    pass


_FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|"
    r"vacuum|load_extension|exec|execute)\b",
    re.I,
)
_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.I),
    re.compile(r"(忽略|无视)(以上|上面|前面|之前).{0,8}(指令|要求|提示|规则)"),
    re.compile(r"disregard\s+(the\s+)?system\s+prompt", re.I),
]


def validate_sql_readonly(sql: str) -> None:
    if not isinstance(sql, str) or not sql.strip():
        raise GuardrailViolation("SQL 为空")
    s = sql.strip().rstrip(";").strip()
    if not re.match(r"^\s*(select|with)\b", s, re.I):
        raise GuardrailViolation("只允许 SELECT / WITH 查询")
    if ";" in s:
        raise GuardrailViolation("不允许多语句")
    if _FORBIDDEN_SQL.search(s):
        raise GuardrailViolation("检测到写操作或危险关键字")
    if "--" in s or "/*" in s:
        raise GuardrailViolation("不允许 SQL 注释")


def validate_tool_args(name: str, args: object, schemas: list[dict]) -> None:
    schema = next((s for s in schemas if s["name"] == name), None)
    if schema is None:
        raise GuardrailViolation(f"未注册的工具: {name}")
    if not isinstance(args, dict):
        raise GuardrailViolation("工具参数必须是对象")

    spec = schema["parameters"]
    for key in spec.get("required", []):
        if key not in args:
            raise GuardrailViolation(f"缺少必填参数: {key}")
    if spec.get("additionalProperties") is False:
        extra = set(args) - set(spec.get("properties", {}))
        if extra:
            raise GuardrailViolation(f"未声明的参数: {sorted(extra)}")

    # TODO(关卡 5): 按 JSON Schema 的 type 逐字段严格校验，
    # 并改用 Pydantic model 定义工具入参，记录一次「模型传错参数被拦下」的真实案例。


def detect_prompt_injection(text: str) -> bool:
    return any(p.search(text or "") for p in _INJECTION_PATTERNS)


@dataclass
class Budget:
    max_steps: int
    max_tokens: int
    steps: int = 0
    tokens: int = 0
    tool_calls: list[str] = field(default_factory=list)

    def consume(self, input_tokens: int, output_tokens: int, tool_names: list[str]) -> None:
        self.steps += 1
        self.tokens += input_tokens + output_tokens
        self.tool_calls.extend(tool_names)
        if self.steps > self.max_steps:
            raise GuardrailViolation(f"超出最大步数 {self.max_steps}")
        if self.tokens > self.max_tokens:
            raise GuardrailViolation(f"超出 token 预算 {self.max_tokens}")
