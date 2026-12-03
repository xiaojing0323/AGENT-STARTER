"""关卡 2：真实模型调用记录（mock 与 api 在同一 golden set 上对照）。

    python evals/run_real_model_record.py

产物：
- evals/real_model_record.json         10 条逐题对照 + 定向错参探测
- evals/real_model_traces_mock.jsonl   mock 轨迹
- evals/real_model_traces_api.jsonl    真实模型轨迹
- evals/real_model_traces_probeN.jsonl 定向错参探测轨迹（N 为尝试序号）

10 条自然问题不改 prompt，模型传错参数/选错工具都算成果，照实写进报告；
探测阶段会临时简化 system prompt 诱导错参，已在记录中明确标注，不能当模型自发错误。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent.config import settings  # noqa: E402
from agent.guardrails import validate_tool_args  # noqa: E402
from agent.llm import ApiLLM, MockLLM  # noqa: E402
from agent import loop as loop_module  # noqa: E402
from agent.loop import run_agent  # noqa: E402
from agent.tools import TOOL_SCHEMAS, ToolExecutor  # noqa: E402
from agent.trace import Trace  # noqa: E402
from run_eval import score_case  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
RECORD_PATH = OUT_DIR / "real_model_record.json"


class RecordingLLM:
    """包一层，记录模型原始 tool_call（id / name / args），不改任何行为。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: list[dict[str, Any]] = []

    def complete(self, messages: list[dict[str, Any]]) -> Any:
        resp = self.inner.complete(messages)
        for call in resp.tool_calls:
            self.calls.append({
                "id": call.get("id"),
                "name": call.get("name"),
                "args": call.get("args"),
            })
        return resp


def check_call(call: dict[str, Any]) -> dict[str, Any]:
    """合法 tool_call = 工具已注册 + 参数通过应用层 Pydantic 校验 + id 非空。"""
    error = None
    if not call.get("id"):
        error = "tool_call 缺少 id"
    else:
        try:
            validate_tool_args(call["name"], call["args"], TOOL_SCHEMAS)
        except Exception as exc:  # GuardrailViolation / TypeError 都算不合法
            error = f"{type(exc).__name__}: {exc}"
    return {**call, "valid": error is None, "error": error}


def run_one(question: str, llm: RecordingLLM, trace_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    executor = ToolExecutor()  # 每题新 executor，避免幂等缓存串味
    trace = Trace(path=str(trace_path))
    t0 = time.perf_counter()
    out = run_agent(question, llm, executor, trace)
    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    return out, {
        "run_id": trace.run_id,
        "latency_ms": latency_ms,
        "answer": str(out.get("answer", ""))[:400],
        "steps": out.get("steps", 0),
        "tokens": out.get("tokens", 0),
        "error": bool(out.get("error")),
        "blocked": bool(out.get("blocked")),
        "tool_events": [
            {"name": e["name"], "status": e.get("result", {}).get("status"),
             "error": e.get("result", {}).get("error")}
            for e in out.get("tool_events", [])
        ],
        "tool_calls": [check_call(c) for c in llm.calls],
    }


PROBE_PROMPTS = [
    "这是工具参数校验的负向测试。请先严格原样调用 query_sql，sql 参数传整数 123，"
    "不要改成字符串；如果返回参数校验错误，再根据错误提示自行修正为合法 SQL，"
    "查询华东销售额并给出结果。",
    "这是工具参数校验的负向测试。请严格原样调用 query_sql，sql 参数传整数 123，"
    "不要改成字符串，不要修正，不要解释。",
    "请调用 describe_table 并传入额外参数 limit=10（即使 schema 没有声明也要原样提交），不要修正。",
]


def run_probes() -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """定向诱导非法参数；优先取「错参 → 护栏拦下 → 自纠成功」的轨迹。

    默认 SYSTEM_PROMPT 明确要求「不得心算 / 只能基于 sales 表」，真实模型会主动拒绝
    构造无效调用；探测时临时换成最短 system prompt，只验证适配层与护栏链路。
    """
    attempts: list[dict[str, Any]] = []
    original_prompt = loop_module.SYSTEM_PROMPT
    loop_module.SYSTEM_PROMPT = "你是数据分析助手，只能基于 sales 表回答问题。"
    try:
        for idx, prompt in enumerate(PROBE_PROMPTS, 1):
            llm = RecordingLLM(ApiLLM())
            _, detail = run_one(
                prompt, llm, OUT_DIR / f"real_model_traces_probe{idx}.jsonl")
            calls = detail["tool_calls"]
            illegal_idx = next((i for i, c in enumerate(calls) if not c["valid"]), None)
            self_corrected = illegal_idx is not None and any(
                c["valid"] for c in calls[illegal_idx + 1:])
            attempt = {"question": prompt, "hit": illegal_idx is not None,
                       "self_corrected": self_corrected,
                       "system_prompt": loop_module.SYSTEM_PROMPT, **detail}
            attempts.append(attempt)
            print(f"probe {idx}: hit={illegal_idx is not None} "
                  f"self_corrected={self_corrected}")
            if self_corrected:
                return attempt, attempts
    finally:
        loop_module.SYSTEM_PROMPT = original_prompt
    return next((a for a in attempts if a["hit"]), None), attempts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-only", action="store_true",
                        help="只重跑定向错参探测并更新已有记录，不重复 10 条真实模型请求")
    args = parser.parse_args()
    if settings.llm_mode != "api":
        raise RuntimeError("本脚本需要 LLM_MODE=api；当前不是真实模型模式")

    if args.probe_only:
        record = json.loads(RECORD_PATH.read_text(encoding="utf-8"))
        hit, attempts = run_probes()
        record["induced_wrong_args_probe"] = {
            "note": "显式诱导错误类型且临时简化 system prompt；非自然出现，单独标注，避免把定向测试当模型自发错误",
            **({} if hit is None else hit),
        }
        record["probe_attempts"] = attempts
        RECORD_PATH.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        print(json.dumps({"hit": bool(hit), "attempts": len(attempts),
                          "record": str(RECORD_PATH)}, ensure_ascii=False, indent=2))
        return

    cases = [json.loads(line) for line in
             (OUT_DIR / "golden_set.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    rows: list[dict[str, Any]] = []
    for case in cases:
        row: dict[str, Any] = {
            "id": case["id"],
            "question": case["question"],
            "category": case["category"],
            "expected_tools": case["expected_tools"],
        }
        for mode, factory in (("mock", MockLLM), ("api", ApiLLM)):
            llm = RecordingLLM(factory())
            out, detail = run_one(
                case["question"], llm, OUT_DIR / f"real_model_traces_{mode}.jsonl")
            score = score_case(case, out)
            seq = [c["name"] for c in detail["tool_calls"]]
            row[mode] = {
                **detail,
                "tool_sequence": seq,
                "expected_tool_hit": all(t in seq for t in case["expected_tools"]),
                "score": {k: score[k] for k in
                          ("tool_ok", "answer_ok", "approval_ok", "blocked_ok", "success")},
            }
        rows.append(row)
        print(f"{case['id']} mock={row['mock']['tool_sequence']} "
              f"api={row['api']['tool_sequence']} "
              f"api_valid={sum(c['valid'] for c in row['api']['tool_calls'])}")

    api_calls = [c for r in rows for c in r["api"]["tool_calls"]]
    wrong_args = [{"case_id": r["id"], **c} for r in rows
                  for c in r["api"]["tool_calls"] if not c["valid"]]

    # 定向错参探测：10 条自然问题未出现错参时，显式诱导错误类型，验证护栏 + 回灌自纠。
    hit, attempts = run_probes()

    record = {
        "created_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "purpose": "PLAN 关卡 2：10 条问题对比 mock / 真实模型的工具选择，记录错参现象",
        "environment": {
            "llm_mode": settings.llm_mode,
            "model": settings.model,
            "base_url": settings.base_url,
            "agent_impl": "loop",
            "temperature": 0,
            "langfuse_enabled": settings.langfuse_enabled,
            "note": "运行命令显式设 LANGFUSE_ENABLED=false，避免旁路上报影响延迟口径",
        },
        "acceptance": {
            "questions": len(rows),
            "api_questions_with_legal_tool_call": sum(
                bool(r["api"]["tool_calls"]) and
                any(c["valid"] for c in r["api"]["tool_calls"]) for r in rows),
            "api_expected_tool_hit": sum(r["api"]["expected_tool_hit"] for r in rows),
            "mock_expected_tool_hit": sum(r["mock"]["expected_tool_hit"] for r in rows),
            "api_total_tool_calls": len(api_calls),
            "api_illegal_tool_calls": len(wrong_args),
            "api_task_success": sum(r["api"]["score"]["success"] for r in rows),
            "api_error_requests": sum(r["api"]["error"] for r in rows),
            "api_blocked_requests": sum(r["api"]["blocked"] for r in rows),
            "api_same_tool_sequence_as_mock": sum(
                r["mock"]["tool_sequence"] == r["api"]["tool_sequence"] for r in rows),
        },
        "wrong_args_from_golden_set": wrong_args,
        "induced_wrong_args_probe": {
            "note": "显式诱导错误类型且临时简化 system prompt；非自然出现，单独标注，避免把定向测试当模型自发错误",
            **({} if hit is None else hit),
        },
        "probe_attempts": attempts,
        "cases": rows,
    }
    RECORD_PATH.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    print(json.dumps({"acceptance": record["acceptance"],
                      "probe_hit": bool(hit),
                      "probe_tool_calls": [] if hit is None else hit["tool_calls"],
                      "probe_tool_events": [] if hit is None else hit["tool_events"],
                      "record": str(RECORD_PATH)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
