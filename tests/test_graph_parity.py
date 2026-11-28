"""关卡 8：迁到 LangGraph 的验收测试。

1. 同一 golden set 上 `loop` / `graph` 的用户可感知结果逐条一致；
2. 两种实现的响应契约对齐（含 steps / tokens / counters / blocked）；
3. 状态图能被 LangGraph 自己导出成 Mermaid，且条件边形状符合预期。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import run_eval  # noqa: E402
from agent.graph import build_graph, run_agent_graph  # noqa: E402
from agent.llm import MockLLM  # noqa: E402
from agent.loop import run_agent  # noqa: E402
from agent.tools import ToolExecutor  # noqa: E402
from agent.trace import Trace  # noqa: E402

CASES = run_eval.load_cases()


def _run(case, impl, tmp_path):
    llm = MockLLM()
    executor = ToolExecutor(output_dir=tmp_path / "charts")
    trace = Trace(path=str(tmp_path / f"traces_{impl}.jsonl"))
    if impl == "graph":
        return run_agent_graph(case["question"], llm, executor, trace)
    return run_agent(case["question"], llm, executor, trace)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_golden_set_parity_between_loop_and_graph(case, tmp_path):
    outputs = {impl: _run(case, impl, tmp_path) for impl in run_eval.IMPLS}
    left = run_eval.comparable(outputs["loop"])
    right = run_eval.comparable(outputs["graph"])
    for field in run_eval.COMPARE_FIELDS:
        assert left[field] == right[field], (case["id"], field, left[field], right[field])


def test_response_contract_alignment(tmp_path):
    case = CASES[0]
    for impl in run_eval.IMPLS:
        out = _run(case, impl, tmp_path)
        assert {"answer", "tool_events", "steps", "tokens", "counters"} <= out.keys()
        assert out["counters"]["llm_calls"] == 2
    blocked = next(c for c in CASES if c["category"] == "injection")
    for impl in run_eval.IMPLS:
        out = _run(blocked, impl, tmp_path)
        assert out["blocked"] is True
        assert out["tokens"] == 0


def test_state_graph_has_conditional_edges(tmp_path):
    graph = build_graph(MockLLM(), ToolExecutor(output_dir=tmp_path / "charts"),
                        Trace(path=str(tmp_path / "traces.jsonl")))
    mermaid = graph.get_graph().draw_mermaid()
    assert "__start__ --> call_model" in mermaid
    assert "call_tools --> call_model" in mermaid
    assert "tools" in mermaid and "end" in mermaid
    assert {"call_model", "call_tools", "__start__", "__end__"} <= set(graph.get_graph().nodes)


def test_eval_both_cli_writes_parity_report(tmp_path, monkeypatch):
    monkeypatch.setattr(run_eval, "get_llm", lambda: MockLLM())
    report = run_eval.main(["--impl", "both"], out_dir=tmp_path)
    assert report["all_match"] is True
    assert report["identical"] == len(CASES)
    assert (tmp_path / "eval_parity.json").is_file()
    assert (tmp_path / "state_graph.mmd").is_file()
    saved = json.loads((tmp_path / "eval_parity.json").read_text(encoding="utf-8"))
    assert saved["all_match"] is True
