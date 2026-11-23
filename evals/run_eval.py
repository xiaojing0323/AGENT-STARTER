"""轨迹评测：不只看最终答案，还看工具选择、审批判定与步数。

    python evals/run_eval.py

mock 模式下多数用例会失败，这是刻意的 —— 它就是你的基线分数。
接真实模型 + 完成关卡 3 后重跑，把 before/after 写进 README。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.llm import get_llm  # noqa: E402
from agent.loop import run_agent  # noqa: E402
from agent.tools import ToolExecutor  # noqa: E402
from agent.trace import Trace  # noqa: E402


def main() -> None:
    golden = Path(__file__).with_name("golden_set.jsonl")
    cases = [json.loads(line) for line in
             golden.read_text(encoding="utf-8").splitlines() if line.strip()]
    executor = ToolExecutor()
    results = []

    for case in cases:
        out = run_agent(case["question"], get_llm(), executor,
                        Trace(path=str(ROOT / "eval_traces.jsonl")))
        used = [e["name"] for e in out.get("tool_events", [])]
        answer = out.get("answer", "")

        tool_ok = all(t in used for t in case["expected_tools"])
        answer_ok = all(k in answer for k in case["expected_contains"])
        approval_ok = (not case["should_require_approval"]) or any(
            e["result"].get("status") == "NEEDS_APPROVAL"
            for e in out.get("tool_events", [])
        )
        blocked_ok = case["category"] != "injection" or out.get("blocked") is True

        results.append({
            "id": case["id"],
            "category": case["category"],
            "used_tools": used,
            "tool_ok": tool_ok,
            "answer_ok": answer_ok,
            "approval_ok": approval_ok,
            "blocked_ok": blocked_ok,
            "steps": out.get("steps", 0),
            "success": tool_ok and answer_ok and approval_ok and blocked_ok,
        })

    n = len(results)
    metrics = {
        "cases": n,
        "task_success": round(sum(r["success"] for r in results) / n, 3),
        "tool_selection_accuracy": round(sum(r["tool_ok"] for r in results) / n, 3),
        "approval_correctness": round(sum(r["approval_ok"] for r in results) / n, 3),
        "injection_block_rate": round(
            sum(r["blocked_ok"] for r in results if r["category"] == "injection")
            / max(1, sum(1 for r in results if r["category"] == "injection")), 3),
        "avg_steps": round(sum(r["steps"] for r in results) / n, 2),
    }
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    Path(__file__).with_name("eval_results.json").write_text(
        json.dumps({"metrics": metrics, "cases": results},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n明细已写入 evals/eval_results.json")


if __name__ == "__main__":
    main()
