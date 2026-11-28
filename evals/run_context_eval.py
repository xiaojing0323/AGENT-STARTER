"""关卡 9 验收脚本：长对话不超上下文预算，产出 evals/context_budget.json。

    python evals/run_context_eval.py                 # 默认 50 轮
    python evals/run_context_eval.py --turns 10     # 快速自测

对照组是「不分层、不裁剪」的朴素拼法：把全部历史原文与完整工具结果一次性塞进
messages。报告里的 max_input_tokens 是分层方案每轮送模型的输入上限实测值，
naive_peak_tokens 是同一轮下朴素拼法的估算值，两者口径相同（同一个估算器）。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.loop import SYSTEM_PROMPT  # noqa: E402
from agent.memory import (  # noqa: E402
    ContextBudget,
    MemoryContext,
    MemoryStore,
    message_tokens,
)

LONG_TEXT = ("华东区域销售额与上月对比、口径说明、渠道拆分、"
             "同比环比、区域排名以及异常波动复核记录。" * 4)
QUESTION = "请按区域汇总销售额，并说明金额口径与数据来源"


def _tool_result(seed: int) -> str:
    rows = [{"month": f"2026-{i:02d}", "region": "华东",
             "product": f"产品{i}", "amount": (seed + i) * 1000}
            for i in range(1, 61)]
    return json.dumps({"status": "OK", "columns": ["month", "region", "product", "amount"],
                       "rows": rows}, ensure_ascii=False)


def _run_messages() -> list[dict[str, Any]]:
    """模拟一次 run 的完整状态：3 轮工具调用 + 3 条大块检索结果。"""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": QUESTION},
    ]
    for i in range(3):
        call_id = f"call_{i}"
        messages.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": call_id, "type": "function", "function": {
                "name": "query_sql", "arguments": '{"sql":"SELECT region, amount FROM sales"}'}}]})
        messages.append({"role": "tool", "tool_call_id": call_id,
                         "content": _tool_result(i)})
    return messages


def _naive_tokens(messages: list[dict[str, Any]], history: list[str]) -> int:
    """朴素拼法：所有历史原文 + 当前 run 的完整 messages，一条都不裁。"""
    naive = [{"role": "system", "content": SYSTEM_PROMPT}]
    naive += [{"role": "user", "content": text} for text in history]
    naive += [m for m in messages if m.get("role") != "system"]
    return sum(message_tokens(m) for m in naive)


def main(argv: list[str] | None = None, *, out_dir: Path | None = None,
         turns: int | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=50, help="长对话轮数")
    args = parser.parse_args(argv)
    n = turns if turns is not None else args.turns
    out_dir = out_dir or Path(__file__).parent

    budget = ContextBudget.from_settings()
    with tempfile.TemporaryDirectory(prefix="context_budget_") as tmp:
        store = MemoryStore(tmp)
        store.set_preferences("interviewer", {"language": "zh", "verbosity": "brief",
                                              "focus": "华东"})
        base = _run_messages()
        history: list[str] = []
        rows: list[dict[str, Any]] = []
        for i in range(n):
            question, answer = f"第{i}轮：{LONG_TEXT}", f"第{i}轮答案：{LONG_TEXT}"
            history.append(question)
            history.append(answer)
            store.record_turn("long_session", question, answer)
            ctx = MemoryContext(store=store, session_id="long_session",
                                user_id="interviewer", question=QUESTION, budget=budget)
            view = ctx.build(base)
            report = view.report
            ids = [m["tool_call_id"] for m in view.messages if m.get("role") == "tool"]
            rows.append({
                "turn": i + 1,
                "total_input": report["total_input"],
                "used": report["used"],
                "within_section_limits": report["within_section_limits"],
                "naive_tokens": _naive_tokens(base, history),
                "summarized_turns": report["layers"]["summarized_turns"],
                "truncated_retrieval_messages": report["truncated"]["retrieval_messages"],
                "tool_pairing_intact": ids == ["call_0", "call_1", "call_2"],
                "critical": report["critical"],
            })
        last = ctx.last_report or {}
        snapshot = store.snapshot("long_session", "interviewer")

    peaks = [row["total_input"] for row in rows]
    naive_peak = max(row["naive_tokens"] for row in rows)
    acceptance = {
        "never_exceeded": all(row["total_input"] <= budget.input_limit for row in rows),
        "all_sections_within_limits": all(row["within_section_limits"] for row in rows),
        "tool_pairing_intact": all(row["tool_pairing_intact"] for row in rows),
        "critical_at_head_and_tail": all(
            row["critical"]["system_prompt"] == "head"
            and row["critical"]["preferences"] == "head"
            and row["critical"]["question_recap"] == "tail"
            and row["critical"]["critical_anchor"] == "tail"
            and row["critical"]["latest_tool_result"] == "tail"
            for row in rows),
    }
    report_json = {
        "config": {"window": budget.window, "ratios": dict(budget.ratios),
                   "limits": budget.limits(), "input_limit": budget.input_limit,
                   "turns": n, "recent_turns": store.recent_turns,
                   "tool_results_per_turn": 3},
        "acceptance": acceptance,
        "summary": {
            "max_input_tokens": max(peaks),
            "avg_input_tokens": round(sum(peaks) / len(peaks), 1),
            "naive_peak_tokens": naive_peak,
            "naive_reduction": round(1 - max(peaks) / naive_peak, 3),
            "summarized_turns": snapshot["layers"]["short_term_summary"]["summarized_turns"],
            "truncated_retrieval_messages": sum(
                row["truncated_retrieval_messages"] for row in rows),
        },
        "placement_example": last.get("placement"),
        "sample_report": last,
        "turns": rows,
    }
    path = out_dir / "context_budget.json"
    path.write_text(json.dumps(report_json, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"acceptance": acceptance, "summary": report_json["summary"],
                      "report": str(path)}, ensure_ascii=False, indent=2))
    return report_json


if __name__ == "__main__":
    main()
