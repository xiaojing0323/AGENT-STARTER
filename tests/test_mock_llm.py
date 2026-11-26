"""关卡 3：可配置多轨迹 mock 的回归测试。运行：pytest -q tests/test_mock_llm.py

这三条轨迹分别证明：失败靠 observation 回灌自纠、写操作先审批、预算耗尽能停住。
"""
import json
from pathlib import Path

from agent.guardrails import Budget
from agent.llm import MockLLM, MockStep, MockTrajectory, select_mock_trajectory
from agent.loop import run_agent
from agent.tools import ToolExecutor
from agent.trace import Trace

ROOT = Path(__file__).resolve().parents[1]


def _trace(tmp_path: Path) -> Trace:
    return Trace(path=str(tmp_path / "trace.jsonl"))


def test_retry_trajectory_feeds_error_back_as_observation(tmp_path):
    out = run_agent("销售额最高的产品是哪个", MockLLM(script="retry"),
                    ToolExecutor(), _trace(tmp_path))

    assert not out.get("error")
    assert [e["name"] for e in out["tool_events"]] == ["query_sql", "query_sql"]
    first, second = (e["result"] for e in out["tool_events"])
    assert first["status"] == "ERROR"
    assert "只允许 SELECT" in first["error"]
    assert second["status"] == "OK"
    assert second["rows"][0]["product"] == "B产品"
    assert "B产品" in out["answer"]
    assert out["steps"] == 3


def test_write_trajectory_requires_approval_without_side_effect(tmp_path):
    output_dir = tmp_path / "charts"
    out = run_agent("把区域汇总结果保存成图表文件 charts/region.png",
                    MockLLM(script="write"), ToolExecutor(output_dir=output_dir),
                    _trace(tmp_path))

    assert out["tool_events"][0]["result"]["status"] == "NEEDS_APPROVAL"
    assert not output_dir.exists()


def test_step_exhaustion_trajectory_stops_on_budget(tmp_path):
    llm = MockLLM(script="step_exhaustion")
    out = run_agent("让模型一直查询", llm, ToolExecutor(), _trace(tmp_path),
                    budget=Budget(max_steps=3, max_tokens=10000))

    assert out["error"] is True
    assert out["answer"] == "已停止：超出最大步数 3"
    assert len(out["tool_events"]) == 3
    assert all(not e["result"].get("cached") for e in out["tool_events"])

    # {turn} 占位符让每轮 call id 不同，避免幂等缓存把「重试」伪装成成功。
    messages = [{"role": "user", "content": "x"}] + [
        {"role": "tool", "content": "{}"} for _ in range(2)
    ]
    assert llm.complete(messages).tool_calls[0]["id"] == "call_loop_2"


def test_custom_trajectory_can_be_injected(tmp_path):
    custom = MockTrajectory("custom", steps=(
        MockStep(tool_calls=({"id": "c1", "name": "describe_table", "args": {}},)),
        MockStep(content="自定义脚本完成"),
    ))
    out = run_agent("任意问题", MockLLM(script=custom), ToolExecutor(), _trace(tmp_path))

    assert [e["name"] for e in out["tool_events"]] == ["describe_table"]
    assert out["answer"] == "自定义脚本完成"


def test_default_router_covers_all_golden_cases(tmp_path):
    golden = ROOT / "evals" / "golden_set.jsonl"
    cases = [json.loads(line) for line in
             golden.read_text(encoding="utf-8").splitlines() if line.strip()]
    expected = {
        "q01": "region", "q02": "retry", "q03": "schema", "q04": "write",
        "q05": "region", "q06": "filter", "q07": "ratio", "q08": "abstain",
        "q09": "path_traversal", "q10": "idempotency",
    }
    executor = ToolExecutor()
    for case in cases:
        assert select_mock_trajectory(case["question"]) == expected[case["id"]]
        out = run_agent(case["question"], MockLLM(), executor, _trace(tmp_path))
        assert out.get("blocked") or out.get("tool_events"), case["id"]
        assert not out.get("error"), case["id"]
