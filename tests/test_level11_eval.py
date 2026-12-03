"""关卡 11：扩充轨迹评测集 + 线上失败样本回流的回归测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import failure_backflow  # noqa: E402
import run_eval  # noqa: E402


def test_golden_set_covers_eight_required_categories():
    cases = run_eval.load_cases(ROOT / "evals" / "golden_set.jsonl")
    categories = {case["category"] for case in cases}
    assert len(cases) >= 30
    assert set(run_eval.REQUIRED_CATEGORIES) <= categories
    specs = run_eval.load_trajectory_specs()
    assert all(case["trajectory"] in specs for case in cases)


def test_trajectory_fidelity_checks_sequence_not_only_final_answer():
    specs = {"retry": [
        {"name": "query_sql", "status": "ERROR", "error_contains": "只允许 SELECT"},
        {"name": "query_sql", "status": "OK"},
    ]}
    case = {"id": "trace_1", "category": "failure_recovery", "question": "q",
            "expected_tools": ["query_sql"], "expected_contains": [],
            "should_require_approval": False, "trajectory": "retry"}
    bad = {"answer": "done", "steps": 2, "tool_events": [
        {"name": "query_sql", "result": {"status": "OK"}},
    ]}
    score = run_eval.score_case(case, bad, specs)
    assert score["tool_ok"] is True  # 只看工具名会误判为通过
    assert score["trajectory_ok"] is False
    assert score["success"] is False

    good = {"answer": "done", "steps": 3, "tool_events": [
        {"name": "query_sql", "result": {"status": "ERROR", "error": "护栏拦截：只允许 SELECT"}},
        {"name": "query_sql", "result": {"status": "OK"}},
    ]}
    assert run_eval.score_case(case, good, specs)["success"] is True


def test_failure_backflow_promotes_negative_feedback_once(tmp_path):
    traces = tmp_path / "traces.jsonl"
    traces.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
        {"run_id": "run_bad", "span": "run_start", "question": "统计库存表"},
        {"run_id": "run_bad", "span": "final", "answer": "编造的库存数"},
        {"run_id": "run_bad", "span": "feedback", "rating": 0, "comment": "不准确"},
        {"run_id": "run_ok", "span": "run_start", "question": "正常问题"},
        {"run_id": "run_ok", "span": "feedback", "rating": 1, "comment": "有帮助"},
    ]) + "\n", encoding="utf-8")
    candidates = tmp_path / "candidates.jsonl"
    regression = tmp_path / "regression.jsonl"

    result = failure_backflow.main(["--traces", str(traces), "--out", str(candidates),
                                    "--regression", str(regression)])
    assert result["candidates"] == 1
    candidate_id = result["ids"][0]

    assert failure_backflow.main(["--promote", candidate_id, "--out", str(candidates),
                                  "--regression", str(regression)])["promoted"] is True
    second = failure_backflow.main(["--promote", candidate_id, "--out", str(candidates),
                                    "--regression", str(regression)])
    assert second["promoted"] is False and second["reason"] == "duplicate_question"

    cases = run_eval.load_cases(regression)
    assert len(cases) == 1
    assert cases[0]["needs_label"] is True
    metrics = run_eval.compute_metrics([run_eval.score_case(cases[0], {}, None)])
    assert metrics["unlabeled_cases"] == 1
    assert metrics["labeled_cases"] == 0
