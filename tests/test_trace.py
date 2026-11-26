"""关卡 4：trace 后端与新增字段回归。运行：pytest -q tests/test_trace.py"""
from __future__ import annotations

import json
from dataclasses import replace

from agent import trace as trace_mod
from agent.config import settings
from agent.llm import MockLLM
from agent.loop import run_agent
from agent.tools import ToolExecutor
from agent.trace import Trace


class _FakeObservationTrace:
    def __init__(self, observations: list[tuple[str, dict]]) -> None:
        self.observations = observations

    def span(self, **kwargs) -> None:
        self.observations.append(("span", kwargs))

    def generation(self, **kwargs) -> None:
        self.observations.append(("generation", kwargs))


class FakeLangfuse:
    """只记录调用、不联网：用于验收 span 形状与四类 span 的契约。"""

    def __init__(self) -> None:
        self.observations: list[tuple[str, dict]] = []
        self.trace_kwargs: dict = {}
        self.scores: list[dict] = []
        self.flushed = 0

    def trace(self, **kwargs) -> _FakeObservationTrace:
        self.trace_kwargs = kwargs
        return _FakeObservationTrace(self.observations)

    def score(self, **kwargs) -> None:
        self.scores.append(kwargs)

    def flush(self) -> None:
        self.flushed += 1


class _FakeV5Observation:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.ended = False

    def end(self) -> None:
        self.ended = True


class FakeV5Langfuse:
    """模拟 Langfuse 5.x：没有 trace()，只有 start_observation / create_score。"""

    def __init__(self) -> None:
        self.observations: list[_FakeV5Observation] = []
        self.scores: list[dict] = []
        self.flushed = 0

    def start_observation(self, **kwargs) -> _FakeV5Observation:
        obs = _FakeV5Observation(kwargs)
        self.observations.append(obs)
        return obs

    def create_score(self, **kwargs) -> None:
        self.scores.append(kwargs)

    def flush(self) -> None:
        self.flushed += 1


def _spans(path) -> list[dict]:
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_span_shape_kept_and_jsonl_written(tmp_path):
    path = tmp_path / "t.jsonl"
    trace = Trace(run_id="r1", path=str(path))
    record = trace.span("custom", answer="ok")
    assert record["run_id"] == "r1" and record["span"] == "custom"
    assert record["answer"] == "ok" and record["ts_ms"] >= 0
    assert "latency_ms" in record
    assert _spans(path)[0] == record
    assert trace.summary() == {"run_id": "r1", "trace_path": str(path)}


def test_llm_span_has_cost_and_latency(tmp_path, monkeypatch):
    priced = replace(settings, input_price_per_million=2.0, output_price_per_million=8.0)
    monkeypatch.setattr(trace_mod, "settings", priced)
    record = Trace(path=str(tmp_path / "p.jsonl")).span(
        "llm", input_tokens=1000, output_tokens=200, latency_ms=12.5)
    assert record["latency_ms"] == 12.5
    assert record["input_cost_usd"] == 0.002
    assert record["output_cost_usd"] == 0.0016
    assert record["cost_usd"] == 0.0036
    assert record["cost_priced"] is True

    monkeypatch.setattr(trace_mod, "settings", replace(
        settings, input_price_per_million=0, output_price_per_million=0))
    unpriced = Trace(path=str(tmp_path / "u.jsonl")).span(
        "llm", input_tokens=10, output_tokens=5)
    assert unpriced["cost_priced"] is False and unpriced["cost_usd"] == 0.0
    assert unpriced["latency_ms"] >= 0


def test_feedback_is_one_span_with_rating(tmp_path):
    record = Trace(path=str(tmp_path / "t.jsonl")).feedback(0.75, "回答准确")
    assert record["span"] == "feedback" and record["rating"] == 0.75
    assert record["comment"] == "回答准确"


def test_one_request_produces_four_langfuse_span_kinds(tmp_path):
    client = FakeLangfuse()
    path = tmp_path / "t.jsonl"
    trace = Trace(path=str(path), langfuse_client=client)
    out = run_agent("按区域汇总销售额", MockLLM(script="region"),
                    ToolExecutor(), trace=trace)
    assert not out.get("blocked") and out["answer"]

    kinds = {kind for kind, _ in client.observations}
    names = {obs["name"] for _, obs in client.observations}
    assert {"span", "generation"} <= kinds
    assert {"guardrail", "llm", "tool", "final"} <= names

    generation = next(obs for kind, obs in client.observations if kind == "generation")
    assert generation["model"] == settings.model
    assert generation["usage"]["total"] > 0
    assert "cost_priced" in generation["metadata"]

    spans = _spans(path)
    llm_span = next(s for s in spans if s["span"] == "llm")
    assert "cost_usd" in llm_span and "latency_ms" in llm_span
    final_span = next(s for s in spans if s["span"] == "final")
    assert final_span["latency_ms"] > 0

    trace.feedback(1, "满意")
    assert client.scores[0]["name"] == "user_feedback"
    assert client.scores[0]["value"] == 1.0
    assert client.scores[0]["trace_id"] == trace.run_id
    trace.summary()
    assert client.flushed >= 1  # run_agent 的 summary 已 flush 过一次，这里只关心确实 flush 了


def test_langfuse_failure_does_not_break_main_chain(tmp_path):
    class BrokenClient:
        def trace(self, **kwargs):
            raise RuntimeError("network down")

    trace = Trace(path=str(tmp_path / "t.jsonl"), langfuse_client=BrokenClient())
    record = trace.span("final", answer="still works")
    assert record["answer"] == "still works"
    assert _spans(tmp_path / "t.jsonl")[0]["span"] == "final"


def test_langfuse_v5_api_without_trace_method(tmp_path):
    """Langfuse 5.x 没有 trace()，四类 span 仍要挂到同一个 trace_id。"""
    client = FakeV5Langfuse()
    trace = Trace(path=str(tmp_path / "t.jsonl"), langfuse_client=client)
    out = run_agent("按区域汇总销售额", MockLLM(script="region"),
                    ToolExecutor(), trace=trace)
    assert not out.get("blocked") and out["answer"]

    payloads = [obs.payload for obs in client.observations]
    assert all(obs.ended for obs in client.observations)
    names = {p["name"] for p in payloads}
    assert {"guardrail", "llm", "tool", "final"} <= names
    assert all(p["trace_context"]["trace_id"] == trace.langfuse_trace_id for p in payloads)
    assert len(trace.langfuse_trace_id) == 32

    generation = next(p for p in payloads if p["as_type"] == "generation")
    assert generation["usage_details"]["input"] > 0
    assert "total" in generation["cost_details"]
    assert "started_at" in generation["metadata"]

    trace.feedback(1, "满意")
    assert client.scores[0]["name"] == "user_feedback"
    assert client.scores[0]["trace_id"] == trace.langfuse_trace_id
    trace.summary()
    assert client.flushed >= 1
