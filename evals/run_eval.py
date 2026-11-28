"""轨迹评测：不只看最终答案，还看工具选择、审批判定与步数。

    python evals/run_eval.py                   # loop 基线
    python evals/run_eval.py --impl graph      # 只跑 LangGraph
    python evals/run_eval.py --impl both       # 双实现一致性 + 状态图导出

关卡 8：both 模式在同一 golden set 上分别跑 loop / graph，逐条比对响应，
产出 eval_parity.json 与 state_graph.mmd（LangGraph 自己画的条件边图）。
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

from agent.llm import get_llm  # noqa: E402
from agent.loop import run_agent  # noqa: E402
from agent.tools import ToolExecutor  # noqa: E402
from agent.trace import Trace  # noqa: E402

IMPLS = ("loop", "graph")
COMPARE_FIELDS = ("answer", "steps", "tokens", "tool_events", "blocked", "error")


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or Path(__file__).with_name("golden_set.jsonl")
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_case(case: dict[str, Any], impl: str, trace_path: Path) -> dict[str, Any]:
    """每次运行都换新的 llm / executor，避免 mock 轨迹与幂等缓存在两种实现间串味。"""
    llm, executor = get_llm(), ToolExecutor()
    trace = Trace(path=str(trace_path))
    if impl == "graph":
        from agent.graph import run_agent_graph
        return run_agent_graph(case["question"], llm, executor, trace)
    return run_agent(case["question"], llm, executor, trace)


def score_case(case: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    used = [e["name"] for e in out.get("tool_events", [])]
    answer = out.get("answer", "")
    tool_ok = all(t in used for t in case["expected_tools"])
    answer_ok = all(k in answer for k in case["expected_contains"])
    approval_ok = (not case["should_require_approval"]) or any(
        e["result"].get("status") == "NEEDS_APPROVAL"
        for e in out.get("tool_events", [])
    )
    blocked_ok = case["category"] != "injection" or out.get("blocked") is True
    return {
        "id": case["id"],
        "category": case["category"],
        "used_tools": used,
        "tool_ok": tool_ok,
        "answer_ok": answer_ok,
        "approval_ok": approval_ok,
        "blocked_ok": blocked_ok,
        "steps": out.get("steps", 0),
        "success": tool_ok and answer_ok and approval_ok and blocked_ok,
    }


def compute_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    injection = [r for r in results if r["category"] == "injection"]
    return {
        "cases": n,
        "task_success": round(sum(r["success"] for r in results) / n, 3),
        "tool_selection_accuracy": round(sum(r["tool_ok"] for r in results) / n, 3),
        "approval_correctness": round(sum(r["approval_ok"] for r in results) / n, 3),
        "injection_block_rate": round(
            sum(r["blocked_ok"] for r in injection) / max(1, len(injection)), 3),
        "avg_steps": round(sum(r["steps"] for r in results) / n, 2),
    }


def comparable(out: dict[str, Any]) -> dict[str, Any]:
    """只保留用户可感知的契约字段：run_id / trace_path 等运行期标识不参与比对。"""
    return {
        "answer": out.get("answer", ""),
        "steps": out.get("steps", 0),
        "tokens": out.get("tokens", 0),
        "blocked": out.get("blocked", False),
        "error": out.get("error", False),
        "tool_events": [
            {"name": e["name"], "status": e.get("result", {}).get("status"),
             "error": e.get("result", {}).get("error")}
            for e in out.get("tool_events", [])
        ],
    }


def export_state_graph() -> str:
    """让 LangGraph 自己导出 Mermaid 条件边图，避免手工画图与代码漂移。"""
    from agent.graph import build_graph

    probe_trace = Path(tempfile.gettempdir()) / "eval_state_graph_probe.jsonl"
    graph = build_graph(get_llm(), ToolExecutor(), Trace(path=str(probe_trace)))
    return graph.get_graph().draw_mermaid()


def main(argv: list[str] | None = None, *, out_dir: Path | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--impl", choices=(*IMPLS, "both"), default="loop")
    args = parser.parse_args(argv)
    out_dir = out_dir or Path(__file__).parent
    both = args.impl == "both"
    impls = IMPLS if both else (args.impl,)

    cases = load_cases()
    scored: dict[str, list[dict[str, Any]]] = {impl: [] for impl in impls}
    parity_rows: list[dict[str, Any]] = []
    for case in cases:
        outputs = {}
        for impl in impls:
            out = run_case(case, impl, out_dir / f"eval_traces_{impl}.jsonl")
            scored[impl].append(score_case(case, out))
            outputs[impl] = out
        if both:
            left, right = comparable(outputs["loop"]), comparable(outputs["graph"])
            diffs = [field for field in COMPARE_FIELDS if left[field] != right[field]]
            parity_rows.append({"id": case["id"], "question": case["question"],
                                "match": not diffs, "differences": diffs,
                                "loop": left, "graph": right})

    metrics = {impl: compute_metrics(scored[impl]) for impl in impls}
    primary = "loop" if both else args.impl
    (out_dir / "eval_results.json").write_text(
        json.dumps({"metrics": metrics[primary], "cases": scored[primary]},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    if both:
        mermaid = export_state_graph()
        (out_dir / "state_graph.mmd").write_text(mermaid, encoding="utf-8")
        identical = sum(row["match"] for row in parity_rows)
        report = {
            "cases": len(cases),
            "compared_fields": list(COMPARE_FIELDS),
            "identical": identical,
            "all_match": identical == len(cases),
            "metrics": metrics,
            "differences": [{"id": r["id"], "fields": r["differences"]}
                            for r in parity_rows if r["differences"]],
            "cases_detail": parity_rows,
            "state_graph_file": str(out_dir / "state_graph.mmd"),
        }
        (out_dir / "eval_parity.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"metrics": metrics, "identical": identical,
                          "all_match": report["all_match"],
                          "differences": report["differences"],
                          "state_graph": report["state_graph_file"]},
                         ensure_ascii=False, indent=2))
        print("\n明细已写入 evals/eval_parity.json 与 evals/state_graph.mmd")
        return report

    print(json.dumps(metrics[primary], ensure_ascii=False, indent=2))
    print("\n明细已写入 evals/eval_results.json")
    return metrics[primary]


if __name__ == "__main__":
    main()
